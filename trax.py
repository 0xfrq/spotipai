from flask import Flask, request, jsonify
from spotapi import JSONSaver, Login, Config, Player, Song
import logging
import time
import threading
import requests
import json

app = Flask(__name__)

player = None
session = None
song_handler = None
logger = logging.getLogger(__name__)
logging.basicConfig(level=logging.INFO)

RADIO_NOW_PLAYING_URL = "https://scraper2.onlineradiobox.com/id.trax?l=0"

current_radio_track_key = None
has_started_playback = False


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
            tracks_data = result.get('data', {}).get('searchV2', {}).get('tracksV2', {})
            items = tracks_data.get('items', [])
            if items and len(items) > 0:
                track_data = items[0].get('item', {}).get('data', {})
                track_id = track_data.get('id')
        if not track_id:
            logger.warning(f"No track found for: {artist} - {title}")
            return None
        logger.info(f"Found Spotify track_id: {track_id}")
        return track_id
    except Exception as e:
        logger.error(f"Spotify search failed: {e}")
        return None


def enqueue_or_play_spotify_track(track_id: str):
    global player, has_started_playback, session
    if not player:
        logger.error("Player not initialized; cannot enqueue/play")
        return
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
                    except:
                        pass
        else:
            player.add_to_queue(track_uri)
            logger.info(f"Added radio track to queue: {track_uri}")
    except Exception as e:
        logger.error(f"Failed to enqueue/play Spotify track {track_id}: {e}")
        try:
            player = Player(session)
            logger.info("Reconnected player after queue error")
        except:
            pass


def poll_radio_loop():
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


@app.route('/')
def home():
    return jsonify({
        "status": "online",
        "message": "Spotify Web Controller",
        "endpoints": {
            "/play": "POST - Play a track (requires 'track' or 'track_id' parameter)",
            "/queue": "POST - Add track to queue (requires 'track' or 'track_id' parameter)",
            "/skip": "POST - Skip to next track",
            "/status": "GET - Check server status",
            "/track": "GET - Get track info by ID (requires 'track_id' parameter)"
        },
        "examples": {
            "play": "POST /play?track=2mlNgAeIBnL78ZriXgrRHz",
            "queue": "POST /queue?track_id=2mlNgAeIBnL78ZriXgrRHz",
            "track": "GET /track?track_id=2mlNgAeIBnL78ZriXgrRHz"
        }
    })


@app.route('/status')
def status():
    return jsonify({
        "player_ready": player is not None,
        "session_active": session is not None,
        "song_handler_ready": song_handler is not None,
        "radio_last_track": current_radio_track_key,
        "radio_polling": True
    })


@app.route('/track')
def get_track():
    global song_handler
    if not song_handler:
        return jsonify({"error": "Song handler not initialized"}), 500
    track_id = request.args.get('track_id') or request.args.get('track')
    if not track_id:
        return jsonify({"error": "Missing 'track_id' parameter"}), 400
    track_id = track_id.replace('spotify:track:', '')
    try:
        track_info = song_handler.get_track_info(track_id)
        track_data = track_info.get('data', {}).get('trackUnion', {})
        track_name = track_data.get('name', 'Unknown')
        first_artist_items = track_data.get('firstArtist', {}).get('items', [])
        if first_artist_items and len(first_artist_items) > 0:
            artist_name = first_artist_items[0].get('profile', {}).get('name', 'Unknown')
        else:
            artist_name = 'Unknown'
        album_info = track_data.get('albumOfTrack', {})
        album_name = album_info.get('name', 'Unknown')
        duration_ms = track_data.get('duration', {}).get('totalMilliseconds', 0)
        return jsonify({
            "success": True,
            "track_name": track_name,
            "artist": artist_name,
            "album": album_name,
            "track_id": track_id,
            "duration_ms": duration_ms
        })
    except Exception as e:
        logger.error(f"Failed to get track info: {e}")
        return jsonify({"error": str(e), "track_id": track_id}), 500


@app.route('/play', methods=['POST'])
def play_track():
    global player
    if not player:
        return jsonify({"error": "Player not initialized"}), 500
    track_id = request.args.get('track') or request.args.get('track_id')
    if not track_id and request.is_json:
        data = request.get_json()
        track_id = data.get('track') or data.get('track_id')
    if not track_id:
        return jsonify({"error": "Missing 'track' or 'track_id' parameter"}), 400
    track_id = track_id.replace('spotify:track:', '')
    track_uri = f"spotify:track:{track_id}"
    try:
        logger.info(f"Playing track: {track_uri}")
        try:
            player.add_to_queue(track_uri)
            time.sleep(0.5)
            player.skip_next()
            logger.info("Track playing via queue method")
            return jsonify({
                "success": True,
                "track_id": track_id,
                "track_uri": track_uri,
                "method": "queue"
            })
        except Exception as e:
            logger.warning(f"Queue method failed, trying direct play: {e}")
            player.play_track(track_uri, track_id)
            logger.info("Track playing via direct method")
            return jsonify({
                "success": True,
                "track_id": track_id,
                "track_uri": track_uri,
                "method": "direct"
            })
    except Exception as e:
        logger.error(f"Failed to play track: {e}")
        return jsonify({"error": str(e)}), 500


@app.route('/queue', methods=['POST'])
def add_to_queue():
    global player
    if not player:
        return jsonify({"error": "Player not initialized"}), 500
    track_id = request.args.get('track') or request.args.get('track_id')
    if not track_id and request.is_json:
        data = request.get_json()
        track_id = data.get('track') or data.get('track_id')
    if not track_id:
        return jsonify({"error": "Missing 'track' or 'track_id' parameter"}), 400
    track_id = track_id.replace('spotify:track:', '')
    track_uri = f"spotify:track:{track_id}"
    try:
        player.add_to_queue(track_uri)
        logger.info(f"Added to queue: {track_uri}")
        return jsonify({
            "success": True,
            "track_id": track_id,
            "track_uri": track_uri,
            "message": "Track added to queue"
        })
    except Exception as e:
        logger.error(f"Failed to add to queue: {e}")
        return jsonify({"error": str(e)}), 500


@app.route('/skip', methods=['POST'])
def skip_track():
    global player
    if not player:
        return jsonify({"error": "Player not initialized"}), 500
    try:
        player.skip_next()
        logger.info("Skipped to next track")
        return jsonify({"success": True, "message": "Skipped to next track"})
    except Exception as e:
        logger.error(f"Failed to skip: {e}")
        return jsonify({"error": str(e)}), 500


if __name__ == "__main__":
    print("Initializing Spotify Web Server...")
    if initialize_spotify():
        print("Server ready!")
        print("\nStarting Flask server on local network...")
        print("   Access from other devices using your local IP address")
        print("   Example: http://192.168.x.x:5000/play?track=TRACK_ID\n")
        poller_thread = threading.Thread(target=poll_radio_loop, daemon=True)
        poller_thread.start()
        print("Radio polling started - checking for new songs every 5 seconds\n")
        app.run(host='0.0.0.0', port=5000, debug=False)
    else:
        print("Failed to initialize Spotify. Check your session.json file.")