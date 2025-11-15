from flask import Flask, request, jsonify
from spotapi import JSONSaver, Login, Config, Player
import logging
import time

app = Flask(__name__)

player = None
session = None
logger = logging.getLogger(__name__)
logging.basicConfig(level=logging.INFO)

def initialize_spotify():
    global player, session
    
    cfg = Config(logger=logger)
    saver = JSONSaver("session.json")
    
    try:
        session = Login.from_saver(
            saver,
            cfg=cfg,
            identifier="tonykriss2222@gmail.com"
        )
        player = Player(session)
        logger.info("Spotify session initialized successfully!")
        return True
    except Exception as e:
        logger.error(f"Failed to initialize Spotify: {e}")
        return False

@app.route('/')
def home():
    return jsonify({
        "status": "online",
        "message": "Spotify Web Controller",
        "endpoints": {
            "/play": "POST - Play a track (requires 'track' or 'track_id' parameter)",
            "/queue": "POST - Add track to queue (requires 'track' or 'track_id' parameter)",
            "/skip": "POST - Skip to next track",
            "/status": "GET - Check server status"
        },
        "examples": {
            "play": "POST /play?track=2mlNgAeIBnL78ZriXgrRHz",
            "queue": "POST /queue?track_id=2mlNgAeIBnL78ZriXgrRHz"
        }
    })

@app.route('/status')
def status():
    return jsonify({
        "player_ready": player is not None,
        "session_active": session is not None
    })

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
        logger.info("✓ Skipped to next track")
        return jsonify({"success": True, "message": "Skipped to next track"})
    except Exception as e:
        logger.error(f"✗ Failed to skip: {e}")
        return jsonify({"error": str(e)}), 500

if __name__ == "__main__":
    print("Initializing Spotify Web Server...")
    
    if initialize_spotify():
        print("Server ready!")
        print("\nStarting Flask server on local network...")
        print("   Access from other devices using your local IP address")
        print("   Example: http://192.168.x.x:5000/play?track=TRACK_ID\n")
        
        app.run(host='0.0.0.0', port=5000, debug=False)
    else:
        print("Failed to initialize Spotify. Check your session.json file.")