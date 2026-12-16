#!/usr/bin/env python3
"""
Text to Voice — a small local web app that turns English text into speech.

Run it:
    python3 text_to_voice.py

It starts a server on http://127.0.0.1:8000 and opens your browser.
Only the Python standard library is used; nothing to install.

Audio comes from Sarvam's Bulbul text-to-speech API, so you need an API key:
    https://dashboard.sarvam.ai  ->  API keys
Either paste it into the app's Settings panel, or set it before starting:
    SARVAM_API_KEY=sk_... python3 text_to_voice.py

Version 1.0.0
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import socket
import ssl
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib import request as urlreq
from urllib.error import HTTPError, URLError

VERSION = "1.0.0"
BUILD_STAMP = "v1.0.0 · built 2026-12-15"

API_URL = "https://api.sarvam.ai/text-to-speech"
MODEL = "bulbul:v4-flash"
LANGUAGE = "en-IN"
MAX_CHARS = 2500          # hard limit of one API request
SAMPLE_RATE = 22050
CODEC = "wav"

# Curated English (en-IN) voices available on bulbul:v4-flash.
# (speaker id, display name, style label, gender)
VOICES = [
    ("simran_en_narration", "Simran", "Narration", "female"),
    ("ritu_en_edtech", "Ritu", "Explainer", "female"),
    ("neha_en_customer", "Neha", "Customer support", "female"),
    ("sanchita_en_companion", "Sanchita", "Warm companion", "female"),
    ("sophia_en_conversational", "Sophia", "Conversational", "female"),
    ("zarina_en_conversation", "Zarina", "Conversation", "female"),
    ("ishita_en_stories", "Ishita", "Storytelling", "female"),
    ("nupur_en_kids", "Nupur", "Kids", "female"),
    ("simran_en_ads", "Simran", "Ad read", "female"),
    ("ritu_en_reels", "Ritu", "Reels / social", "female"),
    ("shalini_en_customer", "Shalini", "Customer", "female"),
    ("payal_en_edtech", "Payal", "Explainer", "female"),
    ("ritu_en_medical", "Ritu", "Medical", "female"),
    ("simran_en_therapist", "Simran", "Calm / soothing", "female"),
    ("ritu_en_latenight", "Ritu", "Late night", "female"),
    ("sanchita_en_market", "Sanchita", "Markets & finance", "female"),
    ("shubh_en_narration", "Shubh", "Narration", "male"),
    ("shubh_en_audiobook", "Shubh", "Audiobook", "male"),
    ("sarang_en_narration", "Sarang", "Narration", "male"),
    ("girish_en_documentary", "Girish", "Documentary", "male"),
    ("kalpit_en_edtech", "Kalpit", "Explainer", "male"),
    ("nachiket_en_ads", "Nachiket", "Ad read", "male"),
    ("ojas_en_social", "Ojas", "Social", "male"),
    ("rohan_en_recovery", "Rohan", "Recovery", "male"),
    ("rustom_en_suspense", "Rustom", "Suspense", "male"),
    ("varun_en_ads", "Varun", "Ad read", "male"),
    ("sunny_en_social", "Sunny", "Social", "male"),
    ("shubh_en_sports", "Shubh", "Sports", "male"),
]


# --------------------------------------------------------------------------
# text splitting and WAV joining
# --------------------------------------------------------------------------

_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")


def split_text(text: str, limit: int = MAX_CHARS) -> list[str]:
    """Split text into pieces of at most `limit` characters, at sentence ends."""
    text = " ".join(text.split())
    if not text:
        return []
    if len(text) <= limit:
        return [text]

    chunks: list[str] = []
    current = ""
    for sentence in _SENTENCE_END.split(text):
        # A single sentence longer than the limit is cut at a space.
        while len(sentence) > limit:
            if current:
                chunks.append(current)
                current = ""
            cut = sentence.rfind(" ", 0, limit)
            if cut <= 0:
                cut = limit
            chunks.append(sentence[:cut].strip())
            sentence = sentence[cut:].strip()
        if not sentence:
            continue
        if not current:
            current = sentence
        elif len(current) + 1 + len(sentence) <= limit:
            current = current + " " + sentence
        else:
            chunks.append(current)
            current = sentence
    if current:
        chunks.append(current)
    return [c for c in chunks if c]


def _wav_parts(data: bytes) -> tuple[bytes, bytes]:
    """Return (fmt chunk body, data chunk body) of a RIFF/WAVE file."""
    if len(data) < 12 or data[:4] != b"RIFF" or data[8:12] != b"WAVE":
        raise ValueError("not a WAV file")
    pos = 12
    fmt = None
    while pos + 8 <= len(data):
        chunk_id = data[pos:pos + 4]
        size = int.from_bytes(data[pos + 4:pos + 8], "little")
        body = data[pos + 8:pos + 8 + size]
        if chunk_id == b"fmt ":
            fmt = body
        elif chunk_id == b"data":
            if fmt is None:
                raise ValueError("WAV data chunk before fmt chunk")
            return fmt, body
        pos += 8 + size + (size & 1)
    raise ValueError("no data chunk in WAV")


def merge_wavs(blobs: list[bytes]) -> bytes:
    """Join several WAV files that share the same format into one."""
    if len(blobs) == 1:
        return blobs[0]
    fmt = None
    pieces: list[bytes] = []
    for blob in blobs:
        chunk_fmt, chunk_data = _wav_parts(blob)
        if fmt is None:
            fmt = chunk_fmt
        elif chunk_fmt != fmt:
            raise ValueError("WAV chunks have different audio formats")
        pieces.append(chunk_data)
    body = b"".join(pieces)
    out = b"RIFF" + (36 + len(body)).to_bytes(4, "little") + b"WAVE"
    out += b"fmt " + len(fmt).to_bytes(4, "little") + fmt
    out += b"data" + len(body).to_bytes(4, "little") + body
    return out


# --------------------------------------------------------------------------
# Sarvam API
# --------------------------------------------------------------------------

class TTSError(Exception):
    def __init__(self, message: str, status: int = 502):
        super().__init__(message)
        self.status = status


def _ssl_context() -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    # Some sandboxes route HTTPS through a proxy with its own root CA.
    extra = "/usr/local/share/ca-certificates/vault-egress-ca.crt"
    if os.path.exists(extra):
        try:
            ctx.load_verify_locations(cafile=extra)
        except Exception:
            pass
    return ctx


def _post_json(url: str, payload: dict, key: str) -> dict:
    body = json.dumps(payload).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if key:
        headers["api-subscription-key"] = key
    req = urlreq.Request(url, data=body, headers=headers, method="POST")
    with urlreq.urlopen(req, timeout=120, context=_ssl_context()) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _sarvam_error(err: HTTPError, key: str = "") -> TTSError:
    raw = ""
    try:
        raw = err.read().decode("utf-8", "replace")
    except Exception:
        pass
    code = message = ""
    try:
        parsed = json.loads(raw)
        info = parsed.get("error") if isinstance(parsed, dict) else None
        if isinstance(info, dict):
            code = info.get("code", "")
            message = info.get("message", "")
        elif isinstance(parsed, dict):
            message = parsed.get("message", "") or json.dumps(parsed)[:300]
    except Exception:
        message = raw[:300]
    detail = f"{code}: {message}" if code else (message or "no details returned")
    detail = detail.strip().rstrip(".")

    if err.code == 403 and "organisation" in message.lower():
        hint = "This account has no Sarvam organisation to bill. Add a payment method on dashboard.sarvam.ai."
    elif err.code in (401, 403) and not key:
        hint = ("No API key was sent. Open Settings in the app and paste your key from "
                "dashboard.sarvam.ai, or start the app with SARVAM_API_KEY set.")
    elif err.code in (401, 403):
        hint = "The API key was refused. Check it at dashboard.sarvam.ai → API keys."
    elif err.code == 402 or code == "insufficient_quota_error":
        hint = "The Sarvam account has no credits left."
    elif err.code == 429:
        hint = "Rate limited — wait a moment and try again."
    elif err.code == 400:
        hint = "The request was rejected. Try a different voice or shorter text."
    else:
        hint = "Sarvam could not generate audio right now. Try again in a moment."
    return TTSError(f"Sarvam API error {err.code} — {detail}. {hint}",
                    status=502 if err.code >= 500 or err.code == 429 else 400)


def synthesize(text: str, speaker: str, pace: float, pitch: float,
               key: str, preprocess: bool = True) -> tuple[bytes, int]:
    """Turn text into one WAV file. Returns (audio bytes, number of chunks)."""
    chunks = split_text(text)
    if not chunks:
        raise TTSError("There is no text to speak.", status=400)

    blobs: list[bytes] = []
    for index, chunk in enumerate(chunks, start=1):
        payload = {
            "text": chunk,
            "language_code": LANGUAGE,
            "model": MODEL,
            "speaker": speaker,
            "pace": pace,
            "pitch": pitch,
            "speech_sample_rate": SAMPLE_RATE,
            "output_audio_codec": CODEC,
            "enable_preprocessing": preprocess,
        }
        try:
            data = _post_json(API_URL, payload, key)
        except HTTPError as err:
            raise _sarvam_error(err, key) from None
        except URLError as err:
            raise TTSError(f"Could not reach the Sarvam API — {err.reason}. "
                           "Check your internet connection.", status=502) from None
        except (socket.timeout, TimeoutError):
            raise TTSError("The Sarvam API timed out. Try shorter text.", status=504) from None

        audios = data.get("audios") if isinstance(data, dict) else None
        if not audios:
            raise TTSError(f"Sarvam returned no audio for part {index} of {len(chunks)}.")
        for encoded in audios:
            try:
                blobs.append(base64.b64decode(encoded))
            except Exception:
                raise TTSError("Sarvam returned audio that could not be decoded.") from None

    return merge_wavs(blobs), len(chunks)


# --------------------------------------------------------------------------
# web page
# --------------------------------------------------------------------------

PAGE = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Text to Voice</title>
<style>
  :root{
    --bg:#f5f6fb; --card:#ffffff; --ink:#14161f; --muted:#63697c;
    --line:#e3e6f0; --accent:#4f46e5; --accent-dark:#4338ca;
    --accent-soft:#eef0ff; --err:#b3261e; --err-bg:#fdecea; --ok:#0f7b4f;
  }
  *{box-sizing:border-box}
  html,body{margin:0;padding:0}
  body{
    background:var(--bg); color:var(--ink); min-height:100vh;
    font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,"Helvetica Neue",Arial,sans-serif;
    font-size:15px; line-height:1.5; -webkit-font-smoothing:antialiased;
    padding:32px 16px 56px;
  }
  .wrap{max-width:760px;margin:0 auto}
  header{margin-bottom:22px}
  h1{font-size:26px;line-height:1.2;margin:0 0 6px;letter-spacing:-.02em}
  .sub{margin:0;color:var(--muted);font-size:14px}
  .card{
    background:var(--card);border:1px solid var(--line);border-radius:14px;
    padding:20px;margin-bottom:16px;
    box-shadow:0 1px 2px rgba(20,22,31,.04);
  }
  label.field{display:block;font-size:13px;font-weight:600;color:var(--ink);margin-bottom:8px}
  textarea{
    width:100%;min-height:150px;resize:vertical;padding:12px 14px;
    border:1px solid var(--line);border-radius:10px;font:inherit;color:inherit;
    background:#fcfcfe;outline:none;transition:border-color .15s,box-shadow .15s;
  }
  textarea:focus{border-color:var(--accent);box-shadow:0 0 0 3px var(--accent-soft);background:#fff}
  .meta{
    display:flex;flex-wrap:wrap;gap:8px 14px;align-items:center;
    margin-top:8px;font-size:12.5px;color:var(--muted);
  }
  .meta .spacer{flex:1}
  .linkbtn{
    background:none;border:none;padding:0;font:inherit;font-size:12.5px;
    color:var(--accent);cursor:pointer;text-decoration:underline;text-underline-offset:2px;
  }
  .row{display:grid;grid-template-columns:1fr 1fr;gap:16px;margin-top:18px}
  .row.first{margin-top:0}
  @media (max-width:600px){ .row{grid-template-columns:1fr} }
  select{
    width:100%;padding:10px 12px;border:1px solid var(--line);border-radius:10px;
    font:inherit;color:inherit;background:#fcfcfe;outline:none;
  }
  select:focus{border-color:var(--accent);box-shadow:0 0 0 3px var(--accent-soft)}
  .slider-head{display:flex;justify-content:space-between;align-items:baseline;margin-bottom:8px}
  .slider-head .val{font-variant-numeric:tabular-nums;color:var(--muted);font-size:12.5px}
  input[type=range]{
    width:100%;-webkit-appearance:none;appearance:none;height:22px;background:transparent;
    margin:0;cursor:pointer;
  }
  input[type=range]::-webkit-slider-runnable-track{height:4px;border-radius:2px;background:var(--line)}
  input[type=range]::-webkit-slider-thumb{
    -webkit-appearance:none;width:16px;height:16px;border-radius:50%;
    background:var(--accent);margin-top:-6px;border:2px solid #fff;
    box-shadow:0 1px 3px rgba(20,22,31,.25);
  }
  input[type=range]::-moz-range-track{height:4px;border-radius:2px;background:var(--line)}
  input[type=range]::-moz-range-thumb{
    width:14px;height:14px;border-radius:50%;background:var(--accent);
    border:2px solid #fff;box-shadow:0 1px 3px rgba(20,22,31,.25);
  }
  .check{display:flex;align-items:center;gap:9px;margin-top:18px;font-size:13.5px;color:var(--muted)}
  .check input{width:16px;height:16px;accent-color:var(--accent);cursor:pointer}
  .actions{display:flex;flex-wrap:wrap;gap:10px;margin-top:20px;align-items:center}
  button.primary{
    background:var(--accent);color:#fff;border:none;border-radius:10px;
    padding:11px 22px;font:inherit;font-weight:600;cursor:pointer;
    transition:background .15s,transform .06s;
  }
  button.primary:hover:not(:disabled){background:var(--accent-dark)}
  button.primary:active:not(:disabled){transform:translateY(1px)}
  button.primary:disabled{opacity:.55;cursor:not-allowed}
  button.ghost{
    background:#fff;color:var(--ink);border:1px solid var(--line);border-radius:10px;
    padding:11px 18px;font:inherit;font-weight:500;cursor:pointer;text-decoration:none;
    display:inline-block;transition:border-color .15s,background .15s;
  }
  button.ghost:hover{border-color:#c9cde0;background:#fafbff}
  .hidden{display:none !important}
  audio{width:100%;margin-top:16px}
  .notice{
    border-radius:10px;padding:11px 14px;font-size:13.5px;margin-top:16px;
    background:var(--accent-soft);color:#312e81;border:1px solid #dfe1ff;
  }
  .error{
    border-radius:10px;padding:11px 14px;font-size:13.5px;margin-top:16px;
    background:var(--err-bg);color:var(--err);border:1px solid #f6cdc9;
    white-space:pre-wrap;word-break:break-word;
  }
  .spin{
    display:inline-block;width:13px;height:13px;border-radius:50%;
    border:2px solid rgba(255,255,255,.45);border-top-color:#fff;
    animation:spin .7s linear infinite;margin-right:8px;vertical-align:-2px;
  }
  @keyframes spin{to{transform:rotate(360deg)}}
  details.settings{margin-top:0}
  details.settings summary{
    cursor:pointer;font-size:13.5px;font-weight:600;color:var(--muted);
    list-style:none;display:flex;align-items:center;gap:7px;
  }
  details.settings summary::-webkit-details-marker{display:none}
  details.settings summary::before{content:"▸";font-size:11px;transition:transform .15s}
  details.settings[open] summary::before{transform:rotate(90deg)}
  details.settings .body{margin-top:14px}
  input[type=password],input[type=text]{
    width:100%;padding:10px 12px;border:1px solid var(--line);border-radius:10px;
    font:inherit;color:inherit;background:#fcfcfe;outline:none;
  }
  input[type=password]:focus,input[type=text]:focus{
    border-color:var(--accent);box-shadow:0 0 0 3px var(--accent-soft);
  }
  .hint{font-size:12.5px;color:var(--muted);margin-top:8px}
  .hint a{color:var(--accent)}
  footer{
    text-align:center;color:#9aa0b4;font-size:11.5px;margin-top:26px;
    font-variant-numeric:tabular-nums;
  }
</style>
</head>
<body>
<div class="wrap">
  <header>
    <h1>Text to Voice</h1>
    <p class="sub">Type anything in English, pick a voice, and get a downloadable audio file.</p>
  </header>

  <div class="card">
    <label class="field" for="text">Your text</label>
    <textarea id="text" placeholder="Type or paste the text you want spoken…" spellcheck="true"></textarea>
    <div class="meta">
      <span id="counter">0 characters</span>
      <span id="chunkinfo"></span>
      <span class="spacer"></span>
      <button class="linkbtn" id="sample">Use sample text</button>
      <button class="linkbtn" id="clear">Clear</button>
    </div>
  </div>

  <div class="card">
    <div class="row first">
      <div>
        <label class="field" for="voice">Voice</label>
        <select id="voice"></select>
      </div>
      <div>
        <div class="slider-head">
          <label class="field" for="pace" style="margin:0">Speed</label>
          <span class="val" id="paceval">1.00×</span>
        </div>
        <input type="range" id="pace" min="0.5" max="2" step="0.05" value="1">
      </div>
    </div>
    <div class="row">
      <div>
        <div class="slider-head">
          <label class="field" for="pitch" style="margin:0">Pitch</label>
          <span class="val" id="pitchval">0.00</span>
        </div>
        <input type="range" id="pitch" min="-0.5" max="0.5" step="0.05" value="0">
      </div>
      <div>
        <div class="check" style="margin-top:6px">
          <input type="checkbox" id="preprocess" checked>
          <label for="preprocess" style="cursor:pointer">Read numbers, dates and symbols naturally</label>
        </div>
      </div>
    </div>

    <div class="actions">
      <button class="primary" id="generate">Generate voice</button>
      <a class="ghost hidden" id="download" download>Download .wav</a>
    </div>

    <div id="status"></div>
    <audio id="player" class="hidden" controls preload="none"></audio>
  </div>

  <div class="card">
    <details class="settings" id="settings">
      <summary>Settings — Sarvam API key</summary>
      <div class="body">
        <label class="field" for="key">API key</label>
        <input type="password" id="key" placeholder="paste your key" autocomplete="off" spellcheck="false">
        <p class="hint" id="keyhint">
          Stored only in this browser, and sent only to this local app. Get a key at
          <a href="https://dashboard.sarvam.ai" target="_blank" rel="noopener">dashboard.sarvam.ai</a> → API keys.
        </p>
        <div class="actions" style="margin-top:12px">
          <button class="ghost" id="savekey">Save key</button>
          <button class="ghost" id="forgetkey">Forget key</button>
        </div>
      </div>
    </details>
  </div>

  <footer>__BUILD_STAMP__</footer>
</div>

<script>
(function () {
  "use strict";

  var MAX_CHARS = __MAX_CHARS__;
  var $ = function (id) { return document.getElementById(id); };
  var textEl = $("text"), voiceEl = $("voice"), paceEl = $("pace"),
      pitchEl = $("pitch"), preprocessEl = $("preprocess"),
      generateEl = $("generate"), downloadEl = $("download"),
      playerEl = $("player"), statusEl = $("status"),
      keyEl = $("key"), settingsEl = $("settings");

  var keyConfigured = false;
  var busy = false;
  var lastUrl = null;

  var SAMPLE = "Hello! This is Text to Voice. Type or paste anything here, choose a voice, " +
               "and press Generate voice to hear it read aloud. It handles numbers like 1,25,000 " +
               "and dates like 15 December 2026 naturally, and you can download the result as a WAV file.";

  function localKey() {
    try { return localStorage.getItem("sarvamApiKey") || ""; } catch (e) { return ""; }
  }

  function voiceOptions(voices) {
    var groups = { female: "Female voices", male: "Male voices" };
    voiceEl.innerHTML = "";
    ["female", "male"].forEach(function (gender) {
      var set = voices.filter(function (v) { return v.gender === gender; });
      if (!set.length) return;
      var group = document.createElement("optgroup");
      group.label = groups[gender];
      set.forEach(function (v) {
        var opt = document.createElement("option");
        opt.value = v.id;
        opt.textContent = v.name + " — " + v.style;
        group.appendChild(opt);
      });
      voiceEl.appendChild(group);
    });
    var saved = null;
    try { saved = localStorage.getItem("sarvamVoice"); } catch (e) {}
    if (saved) {
      for (var i = 0; i < voiceEl.options.length; i++) {
        if (voiceEl.options[i].value === saved) { voiceEl.selectedIndex = i; break; }
      }
    }
    if (!voiceEl.value && voiceEl.options.length) voiceEl.selectedIndex = 0;
  }

  function updateCounter() {
    var n = textEl.value.length;
    $("counter").textContent = n.toLocaleString("en-IN") + (n === 1 ? " character" : " characters");
    var chunks = Math.max(1, Math.ceil(n / MAX_CHARS));
    $("chunkinfo").textContent = n > MAX_CHARS
      ? "· split into " + chunks + " parts automatically"
      : "";
    $("chunkinfo").style.color = n > MAX_CHARS ? "#8a5a00" : "";
  }

  function setStatus(html, kind) {
    statusEl.innerHTML = "";
    if (!html) return;
    var div = document.createElement("div");
    div.className = kind === "error" ? "error" : "notice";
    div.innerHTML = html;
    statusEl.appendChild(div);
  }

  function setBusy(value) {
    busy = value;
    generateEl.disabled = value;
    generateEl.innerHTML = value
      ? '<span class="spin"></span>Generating…'
      : "Generate voice";
  }

  function showError(message) {
    setStatus(message.replace(/</g, "&lt;"), "error");
  }

  function refreshKeyState() {
    var has = keyConfigured || !!localKey();
    $("keyhint").textContent = "";
    if (keyConfigured) {
      $("keyhint").innerHTML = "An API key is already set for this app (from the SARVAM_API_KEY environment variable). " +
        "You can leave this empty.";
      keyEl.placeholder = "not needed";
    } else {
      $("keyhint").innerHTML = "Stored only in this browser, and sent only to this local app. Get a key at " +
        '<a href="https://dashboard.sarvam.ai" target="_blank" rel="noopener">dashboard.sarvam.ai</a> → API keys.';
      keyEl.placeholder = "paste your key";
    }
    if (!has) {
      settingsEl.open = true;
      $("key").value = "";
    } else if (localKey()) {
      $("key").value = localKey();
      settingsEl.open = false;
    } else {
      settingsEl.open = false;
    }
  }

  function saveVoiceChoice() {
    try { localStorage.setItem("sarvamVoice", voiceEl.value); } catch (e) {}
  }

  // ---- generate -----------------------------------------------------------

  function generate() {
    if (busy) return;
    var text = textEl.value.trim();
    if (!text) {
      showError("Add some text first.");
      textEl.focus();
      return;
    }
    var key = localKey();
    if (!keyConfigured && !key) {
      showError("Add your Sarvam API key under Settings below, then press Generate voice again.");
      settingsEl.open = true;
      keyEl.focus();
      return;
    }

    setBusy(true);
    setStatus("Generating audio…");
    downloadEl.classList.add("hidden");

    fetch("/api/tts", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-Sarvam-Key": key
      },
      body: JSON.stringify({
        text: text,
        speaker: voiceEl.value,
        pace: parseFloat(paceEl.value),
        pitch: parseFloat(pitchEl.value),
        preprocess: preprocessEl.checked
      })
    }).then(function (resp) {
      var type = resp.headers.get("Content-Type") || "";
      if (!resp.ok || type.indexOf("audio") === -1) {
        return resp.json().catch(function () { return {}; }).then(function (body) {
          throw new Error(body.error || ("The server returned " + resp.status + "."));
        });
      }
      var chunks = resp.headers.get("X-Audio-Chunks") || "1";
      return resp.blob().then(function (blob) {
        return { blob: blob, chunks: chunks };
      });
    }).then(function (result) {
      if (lastUrl) URL.revokeObjectURL(lastUrl);
      lastUrl = URL.createObjectURL(result.blob);
      playerEl.src = lastUrl;
      playerEl.classList.remove("hidden");
      var kb = Math.round(result.blob.size / 1024);
      var name = "voice-" + new Date().toISOString().slice(0, 19).replace(/[:T]/g, "-") + ".wav";
      downloadEl.href = lastUrl;
      downloadEl.download = name;
      downloadEl.classList.remove("hidden");
      setStatus("Ready — " + kb.toLocaleString("en-IN") + " KB" +
        (result.chunks > 1 ? " in " + result.chunks + " parts" : "") + ".");
      playerEl.play().catch(function () { /* browser may want a click */ });
    }).catch(function (err) {
      showError(err.message || "Something went wrong.");
    }).then(function () {
      setBusy(false);
    });
  }

  // ---- wiring -------------------------------------------------------------

  textEl.addEventListener("input", updateCounter);
  paceEl.addEventListener("input", function () {
    $("paceval").textContent = parseFloat(paceEl.value).toFixed(2) + "×";
  });
  pitchEl.addEventListener("input", function () {
    var v = parseFloat(pitchEl.value);
    $("pitchval").textContent = (v > 0 ? "+" : "") + v.toFixed(2);
  });
  voiceEl.addEventListener("change", saveVoiceChoice);
  generateEl.addEventListener("click", generate);
  textEl.addEventListener("keydown", function (e) {
    if ((e.ctrlKey || e.metaKey) && e.key === "Enter") { e.preventDefault(); generate(); }
  });

  $("sample").addEventListener("click", function () {
    textEl.value = SAMPLE;
    updateCounter();
    textEl.focus();
  });
  $("clear").addEventListener("click", function () {
    textEl.value = "";
    updateCounter();
    setStatus("");
    playerEl.classList.add("hidden");
    downloadEl.classList.add("hidden");
    textEl.focus();
  });

  $("savekey").addEventListener("click", function () {
    var value = keyEl.value.trim();
    if (!value) { showError("Paste a key first."); return; }
    try { localStorage.setItem("sarvamApiKey", value); } catch (e) {}
    setStatus("API key saved in this browser.");
    settingsEl.open = false;
  });
  $("forgetkey").addEventListener("click", function () {
    try { localStorage.removeItem("sarvamApiKey"); } catch (e) {}
    keyEl.value = "";
    setStatus("API key removed from this browser.");
  });

  updateCounter();
  refreshKeyState();

  fetch("/api/config")
    .then(function (r) { return r.json(); })
    .then(function (cfg) {
      keyConfigured = !!cfg.keyConfigured;
      if (cfg.maxChars) MAX_CHARS = cfg.maxChars;
      voiceOptions(cfg.voices || []);
      refreshKeyState();
      updateCounter();
    })
    .catch(function () {
      showError("Could not load the app configuration. Reload the page.");
    });
})();
</script>
</body>
</html>
"""


# --------------------------------------------------------------------------
# HTTP server
# --------------------------------------------------------------------------

class Handler(BaseHTTPRequestHandler):
    server_version = "TextToVoice/" + VERSION
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # concise one-line log
        sys.stderr.write("  %s\n" % (fmt % args))

    # -- helpers ----------------------------------------------------------

    def _send(self, status: int, body: bytes, content_type: str,
              extra_headers: dict | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for name, value in (extra_headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, status: int, payload: dict) -> None:
        self._send(status, json.dumps(payload).encode("utf-8"),
                   "application/json; charset=utf-8")

    def _page(self) -> bytes:
        return (PAGE.replace("__BUILD_STAMP__", BUILD_STAMP)
                    .replace("__MAX_CHARS__", str(MAX_CHARS))
                    .encode("utf-8"))

    # -- routes -----------------------------------------------------------

    def do_GET(self) -> None:
        path = self.path.split("?", 1)[0]
        if path in ("/", "/index.html"):
            self._send(200, self._page(), "text/html; charset=utf-8")
        elif path == "/api/config":
            self._json(200, {
                "keyConfigured": bool(os.environ.get("SARVAM_API_KEY", "").strip()),
                "maxChars": MAX_CHARS,
                "model": MODEL,
                "voices": [
                    {"id": vid, "name": name, "style": style, "gender": gender}
                    for vid, name, style, gender in VOICES
                ],
            })
        elif path == "/favicon.ico":
            self._send(204, b"", "image/x-icon")
        else:
            self._json(404, {"error": "Not found"})

    def do_POST(self) -> None:
        path = self.path.split("?", 1)[0]
        if path != "/api/tts":
            self._json(404, {"error": "Not found"})
            return

        try:
            length = int(self.headers.get("Content-Length") or 0)
            if length <= 0 or length > 1_000_000:
                self._json(400, {"error": "Empty or oversized request."})
                return
            body = json.loads(self.rfile.read(length).decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            self._json(400, {"error": "Malformed request body."})
            return

        text = str(body.get("text") or "").strip()
        if not text:
            self._json(400, {"error": "Add some text first."})
            return

        valid_speakers = {v[0] for v in VOICES}
        speaker = str(body.get("speaker") or "")
        if speaker not in valid_speakers:
            speaker = VOICES[0][0]

        try:
            pace = min(2.0, max(0.5, float(body.get("pace", 1.0))))
        except (TypeError, ValueError):
            pace = 1.0
        try:
            pitch = min(0.5, max(-0.5, float(body.get("pitch", 0.0))))
        except (TypeError, ValueError):
            pitch = 0.0
        preprocess = bool(body.get("preprocess", True))

        key = os.environ.get("SARVAM_API_KEY", "").strip()
        if not key:
            key = (self.headers.get("X-Sarvam-Key") or "").strip()

        started = time.time()
        try:
            audio, chunks = synthesize(text, speaker, pace, pitch, key, preprocess)
        except TTSError as err:
            self._json(err.status, {"error": str(err)})
            return
        except Exception as err:  # never leave the page hanging
            self._json(500, {"error": "Unexpected error: %s" % err})
            return

        sys.stderr.write("  generated %d KB in %.1fs (%d chunk%s, %s)\n" % (
            len(audio) // 1024, time.time() - started, chunks,
            "" if chunks == 1 else "s", speaker))

        self._send(200, audio, "audio/wav", {
            "X-Audio-Chunks": str(chunks),
            "Content-Disposition": 'inline; filename="voice.wav"',
        })


# --------------------------------------------------------------------------
# entry point
# --------------------------------------------------------------------------

def _free_port(host: str, start: int) -> int:
    for port in range(start, start + 20):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                sock.bind((host, port))
                return port
            except OSError:
                continue
    raise SystemExit("No free port found near %d." % start)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Text to Voice — a local web app for English speech synthesis.")
    parser.add_argument("--port", type=int, default=8000, help="port to listen on (default 8000)")
    parser.add_argument("--host", default="127.0.0.1", help="host to bind (default 127.0.0.1)")
    parser.add_argument("--no-browser", action="store_true", help="do not open a browser")
    parser.add_argument("--version", action="store_true", help="print the version and exit")
    args = parser.parse_args()

    if args.version:
        print("Text to Voice %s (%s)" % (VERSION, BUILD_STAMP))
        return

    port = _free_port(args.host, args.port)
    url = "http://%s:%d/" % (args.host, port)
    server = ThreadingHTTPServer((args.host, port), Handler)
    server.daemon_threads = True

    print("Text to Voice %s" % BUILD_STAMP)
    print("Open %s" % url)
    if not os.environ.get("SARVAM_API_KEY", "").strip():
        print("No SARVAM_API_KEY set — paste your key in the app's Settings panel.")
    print("Press Ctrl+C to stop.\n")

    if not args.no_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
