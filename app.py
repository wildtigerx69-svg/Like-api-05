from flask import Flask, request, jsonify
import asyncio
from Crypto.Cipher import AES
from Crypto.Util.Padding import pad
from google.protobuf.json_format import MessageToJson
from google.protobuf.message import DecodeError
import binascii
import aiohttp
import requests
import json
import os
import base64
import re
import urllib3
import like_pb2
import like_count_pb2
import uid_generator_pb2

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

app = Flask(__name__)

OB_VERSION = "OB56"
APP_VERSION = "1.132.12"

AES_KEY = b'4>!?DMF*4U+:T$.4'
AES_IV = b'tru1*eN!tIC.b}j~'

REGION_TO_SERVER = {
    "BD":  "https://clientbp.ppmainecoonghj.com",
    "IND": "https://clientbp.freefireind.in",
    "ID":  "https://clientbp.ppmainecoonghj.com",
    "ME":  "https://clientbp.ppmainecoonghj.com",
    "PK":  "https://clientbp.ppmainecoonghj.com",
    "RU":  "https://clientbp.ppmainecoonghj.com",
    "BR":  "https://client.us.freefiremobile.com",
    "US":  "https://client.us.freefiremobile.com",
    "SAC": "https://client.us.freefiremobile.com",
    "NA":  "https://client.us.freefiremobile.com",
}

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

API_KEY = os.getenv("API_KEY", "SHADMAN")


def _extract_jwt_claim(token, claim):
    try:
        parts = token.split(".")
        if len(parts) < 2:
            return None
        p = parts[1] + "=" * (-len(parts[1]) % 4)
        payload = json.loads(base64.urlsafe_b64decode(p).decode("utf-8", errors="ignore"))
        return payload.get(claim)
    except Exception:
        return None


def _extract_release_version(token):
    jwt_ob = _extract_jwt_claim(token, "release_version") or _extract_jwt_claim(token, "releaseVersion")
    if jwt_ob:
        m = re.search(r"OB\d+", str(jwt_ob))
        if m:
            return m.group(0)
        return str(jwt_ob)
    return OB_VERSION


def get_server_url(server_name):
    return REGION_TO_SERVER.get(server_name.upper(), REGION_TO_SERVER["BD"]).rstrip("/")


def load_tokens(server_name):
    try:
        if server_name == "IND":
            filename = "token_ind.json"
        elif server_name in {"BR", "US", "SAC", "NA"}:
            filename = "token_br.json"
        else:
            filename = "token_bd.json"

        filepath = os.path.join(BASE_DIR, filename)
        if not os.path.exists(filepath):
            app.logger.error(f"Token file not found: {filepath}")
            return None

        with open(filepath, "r", encoding="utf-8") as f:
            raw = json.load(f)

        tokens = []
        seen = set()
        if isinstance(raw, list):
            for item in raw:
                tok = item.get("token") or item.get("jwt_token") if isinstance(item, dict) else (item if isinstance(item, str) else None)
                if tok and tok not in seen:
                    seen.add(tok)
                    tokens.append({"token": tok})
        return tokens if tokens else None
    except Exception as e:
        app.logger.error(f"Error loading tokens for server {server_name}: {e}")
        return None


def encrypt_message(plaintext):
    try:
        cipher = AES.new(AES_KEY, AES.MODE_CBC, AES_IV)
        padded_message = pad(plaintext, AES.block_size)
        encrypted_message = cipher.encrypt(padded_message)
        return binascii.hexlify(encrypted_message).decode("utf-8")
    except Exception as e:
        app.logger.error(f"Error encrypting message: {e}")
        return None


def create_protobuf_message(user_id, region):
    try:
        message = like_pb2.like()
        message.uid = int(user_id)
        message.region = region
        return message.SerializeToString()
    except Exception as e:
        app.logger.error(f"Error creating protobuf message: {e}")
        return None


def create_uid_protobuf(uid):
    try:
        message = uid_generator_pb2.uid_generator()
        message.saturn_ = int(uid)
        message.garena = 1
        return message.SerializeToString()
    except Exception as e:
        app.logger.error(f"Error creating uid protobuf: {e}")
        return None


def enc(uid):
    protobuf_data = create_uid_protobuf(uid)
    if protobuf_data is None:
        return None
    return encrypt_message(protobuf_data)


def decode_protobuf(binary):
    try:
        items = like_count_pb2.Info()
        items.ParseFromString(binary)
        return items
    except DecodeError as e:
        app.logger.error(f"Error decoding Protobuf data: {e}")
        return None
    except Exception as e:
        app.logger.error(f"Unexpected error during protobuf decoding: {e}")
        return None


def get_player_info(encrypted_uid, server_name, token, release_version):
    try:
        url = f"{get_server_url(server_name)}/GetPlayerPersonalShow"
        edata = bytes.fromhex(encrypted_uid)
        headers = {
            'User-Agent': "Dalvik/2.1.0 (Linux; U; Android 9; ASUS_Z01QD Build/PI)",
            'Authorization': f"Bearer {token}",
            'Content-Type': "application/x-www-form-urlencoded",
            'X-GA': "v1 1",
            'ReleaseVersion': release_version,
        }
        response = requests.post(url, data=edata, headers=headers, verify=False, timeout=10)
        if response.status_code != 200 or not response.content:
            app.logger.error(f"GetPlayerPersonalShow HTTP {response.status_code}")
            return None
        return decode_protobuf(response.content)
    except Exception as e:
        app.logger.error(f"Error in get_player_info: {e}")
        return None


async def send_like_request(session, semaphore, edata, token, url, release_version):
    async with semaphore:
        headers = {
            'User-Agent': "Dalvik/2.1.0 (Linux; U; Android 9; ASUS_Z01QD Build/PI)",
            'Authorization': f"Bearer {token}",
            'Content-Type': "application/x-www-form-urlencoded",
            'X-GA': "v1 1",
            'X-Unova': "1",
            'ReleaseVersion': release_version,
        }
        try:
            async with session.post(url, data=edata, headers=headers, ssl=False) as response:
                return response.status
        except Exception as e:
            app.logger.error(f"Exception in send_like_request: {e}")
            return 500


async def send_multiple_requests(uid, server_name, url, tokens, release_version):
    protobuf_message = create_protobuf_message(uid, server_name)
    if protobuf_message is None:
        return []
    encrypted_uid = encrypt_message(protobuf_message)
    if encrypted_uid is None:
        return []

    edata = bytes.fromhex(encrypted_uid)
    semaphore = asyncio.Semaphore(30)
    timeout = aiohttp.ClientTimeout(total=8)
    connector = aiohttp.TCPConnector(limit=50, ssl=False)

    async with aiohttp.ClientSession(timeout=timeout, connector=connector) as session:
        tasks = [
            send_like_request(session, semaphore, edata, item["token"], url, release_version)
            for item in tokens[:220]
        ]
        return await asyncio.gather(*tasks, return_exceptions=True)


@app.route('/', methods=['GET'])
def root():
    return jsonify({
        "status": "online",
        "version": OB_VERSION,
        "app_version": APP_VERSION,
    })


@app.route('/like', methods=['GET'])
def handle_requests():
    provided_key = request.args.get("key")

    if not provided_key or provided_key != API_KEY:
        return jsonify({
            "status": False,
            "error": "Invalid or missing API key"
        }), 401

    uid = request.args.get("uid")
    server_name = request.args.get("server_name", "").upper()

    if not uid or not server_name:
        return jsonify({"error": "UID and server_name are required"}), 400

    valid_servers = list(REGION_TO_SERVER.keys())
    if server_name not in valid_servers:
        return jsonify({"error": f"Invalid server. Use: {valid_servers}"}), 400

    try:
        tokens = load_tokens(server_name)
        if not tokens:
            return jsonify({"error": f"No tokens found for {server_name}. Run token refresh first."}), 500

        encrypted_uid = enc(uid)
        if encrypted_uid is None:
            return jsonify({"error": "Encryption of UID failed."}), 500

        # Find a working token for player info lookup
        working_token = None
        release_version = OB_VERSION
        before = None
        for item in tokens[:10]:
            cand_token = item["token"]
            cand_rel = _extract_release_version(cand_token)
            info = get_player_info(encrypted_uid, server_name, cand_token, cand_rel)
            if info is not None:
                working_token = cand_token
                release_version = cand_rel
                before = info
                break

        if before is None:
            return jsonify({"error": "Failed to retrieve initial player info. Tokens may be expired or UID invalid.", "status": 0}), 200

        data_before = json.loads(MessageToJson(before))
        before_like = int(data_before.get('AccountInfo', {}).get('Likes', 0))

        like_url = f"{get_server_url(server_name)}/LikeProfile"
        asyncio.run(send_multiple_requests(uid, server_name, like_url, tokens, release_version))

        after = get_player_info(encrypted_uid, server_name, working_token, release_version)
        if after is None:
            return jsonify({"error": "Failed to retrieve player info after like requests.", "status": 0}), 200

        data_after = json.loads(MessageToJson(after))
        after_like = int(data_after.get('AccountInfo', {}).get('Likes', 0))
        player_uid = int(data_after.get('AccountInfo', {}).get('UID', 0))
        player_name = str(data_after.get('AccountInfo', {}).get('PlayerNickname', ''))
        like_given = after_like - before_like
        status = 1 if like_given != 0 else 2

        return jsonify({
            "LikesGivenByAPI": like_given,
            "LikesafterCommand": after_like,
            "LikesbeforeCommand": before_like,
            "PlayerNickname": player_name,
            "UID": player_uid,
            "status": status
        })
    except Exception as e:
        app.logger.error(f"Error processing request: {e}")
        return jsonify({"error": str(e), "status": 0}), 500


if __name__ == '__main__':
    app.run(host='0.0.0.0', port=5001, debug=True, use_reloader=False)
