from flask import Flask, request, jsonify, send_from_directory
from spotapi import JSONSaver, Login, Config, Player, Song
import logging
import time
import threading
import requests
import json
import subprocess
import os
import shutil
from pathlib import Path
import msvcrt
import zmq

app = Flask(__name__)

player = None
session = None
song_handler = None
logger = logging.getLogger(__name__)
logging.basicConfig(level=logging.INFO)

RADIO_NOW_PLAYING_URL = "https://scraper2.onlineradiobox.com/id.trax?l=0"

current_radio_track_key = None
has_started_playback = False

HLS_OUTPUT_DIR = Path("hls_stream")
HLS_PLAYLIST = "stream.m3u8"
ffmpeg_process = None

zmq_ctx = zmq.Context()
zmq_socket = None
ZMQ_ADDR = os.getenv("FFMPEG_ZMQ_ADDR", "tcp://127.0.0.1:5555")


def initialize_spotify():
    global player, session, song_handler
    cfg = Config(logger=logger)
    saver = JSONSaver("session.json")
    try:
        session = Login.from_saver(saver, cfg=cfg, identifier="tonykriss2222@gmail.com")
        player = Player(session)
        song_handler = Song(client=session.client)
        logger.info("Spotify session initialized successfully!")
        return True
    except Exception as e:
        logger.error(f"Failed to initialize Spotify: {e}")
        return False


def setup_hls_directory():
    if HLS_OUTPUT_DIR.exists():
        shutil.rmtree(HLS_OUTPUT_DIR)
    HLS_OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    playlist_path = HLS_OUTPUT_DIR / HLS_PLAYLIST
    with open(playlist_path, "w", encoding="utf-8") as f:
        f.write(
            "#EXTM3U\n"
            "#EXT-X-VERSION:3\n"
            "#EXT-X-TARGETDURATION:4\n"
            "#EXT-X-MEDIA-SEQUENCE:0\n"
        )
    logger.info(f"HLS directory and placeholder playlist created: {playlist_path}")


def init_zmq_client():
    global zmq_socket
    zmq_socket = zmq_ctx.socket(zmq.REQ)
    zmq_socket.connect(ZMQ_ADDR)
    logger.info(f"Connected ZMQ client to {ZMQ_ADDR}")


def send_zmq_command(cmd: str):
    global zmq_socket
    if not zmq_socket:
        logger.warning("ZMQ socket not initialized")
        return
    try:
        logger.info(f"Sending ZMQ command: {cmd}")
        zmq_socket.send_string(cmd)
        reply = zmq_socket.recv_string()
        logger.info(f"ZMQ reply: {reply}")
    except Exception as e:
        logger.error(f"Failed to send ZMQ command '{cmd}': {e}")


def build_ffmpeg_cmd():
    output_path = HLS_OUTPUT_DIR / HLS_PLAYLIST

    cable_dev = 'audio=CABLE Output (VB-Audio Virtual Cable)'
    mic_dev = 'audio=Microphone Array (Realtek(R) Audio)'

    ffmpeg_cmd = [
        "ffmpeg",
        "-re",
        "-f", "dshow",
        "-i", cable_dev,
        "-f", "dshow",
        "-i", mic_dev,
        "-filter_complex",
        "[0:a]volume@song=volume=1[song];"
        "[1:a]azmq,volume@mic=volume=0[mic];"
        "[song][mic]amix=inputs=2:normalize=0[aout]",
        "-map", "[aout]",
        "-c:a", "aac",
        "-b:a", "128k",
        "-ar", "44100",
        "-ac", "2",
        "-f", "hls",
        "-hls_time", "4",
        "-hls_list_size", "10",
        "-hls_flags", "delete_segments",
        "-hls_segment_filename", str(HLS_OUTPUT_DIR / "segment_%03d.ts"),
        str(output_path),
    ]
    return ffmpeg_cmd


def start_hls_stream():
    global ffmpeg_process
    if ffmpeg_process and ffmpeg_process.poll() is None:
        logger.info("HLS stream already running")
        return True

    setup_hls_directory()
    ffmpeg_cmd = build_ffmpeg_cmd()

    try:
        logger.info("Starting FFmpeg HLS stream (VB + Mic with azmq)...")
        ffmpeg_process = subprocess.Popen(
            ffmpeg_cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            universal_newlines=True
        )

        def monitor_ffmpeg():
            for line in ffmpeg_process.stderr:
                line = line.strip()
                if line:
                    logger.info(f"FFmpeg: {line}")

        monitor_thread = threading.Thread(target=monitor_ffmpeg, daemon=True)
        monitor_thread.start()
        logger.info("HLS stream started successfully!")
        return True
    except Exception as e:
        logger.error(f"Failed to start HLS stream: {e}")
        return False


def stop_hls_stream():
    global ffmpeg_process
    if ffmpeg_process and ffmpeg_process.poll() is None:
        ffmpeg_process.terminate()
        try:
            ffmpeg_process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            ffmpeg_process.kill()
        ffmpeg_process = None
        logger.info("HLS stream stopped")


def keyboard_listener():
    logger.info(
        "Keyboard listener started: "
        "'1' = mute mic, '2' = unmute mic, "
        "'8' = song 100%, '9' = song 50%, '0' = song 0%"
    )
    while True:
        ch = msvcrt.getch()
        if ch == b"1":
            send_zmq_command("volume@mic volume 0")
        elif ch == b"2":
            send_zmq_command("volume@mic volume 1")
        elif ch == b"8":
            send_zmq_command("volume@song volume 1")
        elif ch == b"9":
            send_zmq_command("volume@song volume 0.5")
        elif ch == b"0":
            send_zmq_command("volume@song volume 0")


def parse_radio_response(text: str) -> dict:
    try:
        return json.loads(text)
    except Exception as e:
        logger.error(f"Failed to parse OnlineRadioBox JSON: {e}")
        return {}


def search_track_on_spotify(artist: str, title: str) -> str | None:
    global song_handler
    if not song_handler:
        logger.warning("Spotify not ready for search")
        return None
    query = f"{artist} {title}"
    logger.info(f"Searching Spotify for: {query}")
    try:
        result = song_handler.query_songs(query, limit=1)
        track_id = None
        if isinstance(result, dict):
            tracks_data = result.get("data", {}).get("searchV2", {}).get("tracksV2", {})
            items = tracks_data.get("items", [])
            if items and len(items) > 0:
                track_data = items[0].get("item", {}).get("data", {})
                track_id = track_data.get("id")
        if not track_id:
            logger.warning(f"No track found for: {artist} - {title}")
            return None
        logger.info(f"Found Spotify track_id: {track_id}")
        return track_id
    except Exception as e:
        logger.error(f"Spotify search failed: {e}")
        return None


def enqueue_or_play_spotify_track(track_id: str):
    global player, has_started_playback, session, ffmpeg_process
    if not player:
        logger.error("Player not initialized; cannot enqueue/play")
        return
    if not (ffmpeg_process and ffmpeg_process.poll() is None):
        start_hls_stream()
    track_uri = f"spotify:track:{track_id}"
    try:
        if not has_started_playback:
            logger.info(f"No playback yet. Starting with: {track_uri}")
            try:
                player.add_to_queue(track_uri)
                time.sleep(0.5)
                player.skip_next()
                has_started_playback = True
                logger.info("Playback started via queue method from radio poller")
            except Exception as e:
                logger.warning(f"Queue-start method failed, trying direct play: {e}")
                try:
                    player.play_track(track_uri, track_id)
                    has_started_playback = True
                    logger.info("Playback started via direct play from radio poller")
                except Exception as e2:
                    logger.error(f"Both playback methods failed: {e2}")
                    try:
                        player = Player(session)
                        logger.info("Reconnected player after error")
                    except Exception:
                        pass
        else:
            player.add_to_queue(track_uri)
            logger.info(f"Added radio track to queue: {track_uri}")
    except Exception as e:
        logger.error(f"Failed to enqueue/play Spotify track {track_id}: {e}")
        try:
            player = Player(session)
            logger.info("Reconnected player after queue error")
        except Exception:
            pass


def poll_radio_and_update_spotify():
    global current_radio_track_key
    logger.info("Radio polling thread started")
    while True:
        try:
            resp = requests.get(RADIO_NOW_PLAYING_URL, timeout=10)
            if resp.status_code != 200:
                logger.warning(f"Radio API returned status {resp.status_code}")
                time.sleep(5)
                continue
            data = parse_radio_response(resp.text)
            title_raw = (data.get("title") or "").strip()
            iArtist = (data.get("iArtist") or "").strip()
            iName = (data.get("iName") or "").strip()
            artist = ""
            song_title = ""
            if " - " in title_raw:
                artist, song_title = [p.strip() for p in title_raw.split(" - ", 1)]
            else:
                artist = iArtist
                song_title = iName
            if artist and song_title:
                key = f"{artist} - {song_title}"
                if key != current_radio_track_key:
                    logger.info(f"New radio song detected: {key}")
                    try:
                        track_id = search_track_on_spotify(artist, song_title)
                        if track_id:
                            enqueue_or_play_spotify_track(track_id)
                            current_radio_track_key = key
                        else:
                            logger.warning(f"Spotify search failed for {key}")
                    except Exception as e:
                        logger.error(f"Error processing new track: {e}")
            else:
                logger.warning("Onlineradiobox missing artist/title")
        except requests.exceptions.RequestException as e:
            logger.error(f"Failed to fetch radio data: {e}")
        except Exception as e:
            logger.error(f"Error in radio polling loop: {e}")
        time.sleep(5)


@app.route("/start_hls", methods=["POST"])
def start_hls():
    ok = start_hls_stream()
    if ok:
        return jsonify({"status": "ok", "playlist_url": "/hls/stream.m3u8"})
    return jsonify({"status": "error"}), 500


@app.route("/stop_hls", methods=["POST"])
def stop_hls():
    stop_hls_stream()
    return jsonify({"status": "stopped"})


@app.route("/hls/<path:filename>")
def hls_files(filename):
    if not HLS_OUTPUT_DIR.exists():
        return jsonify({"error": "HLS stream not started"}), 404
    return send_from_directory(HLS_OUTPUT_DIR, filename)


@app.route("/health", methods=["GET"])
def health():
    running = ffmpeg_process is not None and ffmpeg_process.poll() is None
    playlist_exists = (HLS_OUTPUT_DIR / HLS_PLAYLIST).exists()
    return jsonify(
        {
            "ffmpeg_running": running,
            "playlist_exists": playlist_exists,
        }
    )


def start_background_radio_poll():
    t = threading.Thread(target=poll_radio_and_update_spotify, daemon=True)
    t.start()


def start_keyboard_listener():
    t = threading.Thread(target=keyboard_listener, daemon=True)
    t.start()


if __name__ == "__main__":
    print("Initializing Spotify Web Server...")
    if initialize_spotify():
        print("Server ready!")
        init_zmq_client()
        start_background_radio_poll()
        start_keyboard_listener()
        print("\nStarting Flask server on local network...")
        app.run(host="0.0.0.0", port=5000, threaded=True)
    else:
        print("Failed to initialize Spotify. Check your session.json file.")
