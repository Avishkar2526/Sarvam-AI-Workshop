# Text to Voice

A lightweight local web app that converts English text into
natural-sounding speech using **Sarvam AI's Bulbul Text-to-Speech API**.

Built during the **Sarvam AI Workshop at IIT Bombay**.

## Features

-   Convert English text into speech from a simple browser-based
    interface.
-   Choose from a curated collection of 27 English voices, with
    different speaking styles.
-   Adjust speech speed and pitch.
-   Enable preprocessing for more natural reading of numbers, dates, and
    symbols.
-   Automatically split long text into chunks of up to 2,500 characters
    per API request and merge the generated WAV audio.
-   Preview generated audio in the browser and download it as a `.wav`
    file.
-   Save or remove your Sarvam API key from the app's Settings panel.
-   Runs locally using Python's standard library; no additional Python
    packages are required.

## Tech Stack

-   **Python 3** --- local HTTP server and application logic.
-   **HTML, CSS, JavaScript** --- browser-based user interface.
-   **Sarvam AI Bulbul** --- text-to-speech generation
    (`bulbul:v4-flash`).
-   **Python standard library** --- HTTP handling, API requests, audio
    processing, and server startup.

## Requirements

-   Python 3
-   An internet connection
-   A Sarvam AI API key with access to the Text-to-Speech API

Create an API key from the [Sarvam AI
Dashboard](https://dashboard.sarvam.ai) under **API keys**.

## Getting Started

### 1. Get the project

Download or clone this repository, then open a terminal in the project
directory.

### 2. Start the app

``` bash
python3 text_to_voice.py
```

The app starts a local server at:

``` text
http://127.0.0.1:8000
```

Your default browser opens automatically. If it does not, copy the
address above into your browser.

### 3. Add your API key

You can provide your API key in either of two ways.

**Option A --- through the app**

1.  Open **Settings --- Sarvam API key**.
2.  Paste your API key.
3.  Select **Save key**.

The key is stored in your browser's local storage for this local app.

**Option B --- through an environment variable**

``` bash
SARVAM_API_KEY=your_api_key_here python3 text_to_voice.py
```

When the environment variable is configured, the app uses it instead of
asking for a key in the browser.

> Keep your API key private. Do not commit it to GitHub or share it
> publicly.

## How to Use

1.  Enter or paste English text in the text box.
2.  Select a voice and speaking style.
3.  Adjust **Speed** and **Pitch** if needed.
4.  Keep preprocessing enabled if you want numbers, dates, and symbols
    to be read more naturally.
5.  Select **Generate voice**.
6.  Listen to the result in the built-in audio player or choose
    **Download .wav**.

You can also use the sample text, clear the text box, and press
`Ctrl + Enter` (or `Cmd + Enter` on macOS) to generate speech.

## Configuration

  Setting                              Details
  ------------------------------------ --------------------------
  Model                                `bulbul:v4-flash`
  Language                             English (India), `en-IN`
  Maximum characters per API request   2,500
  Audio sample rate                    22,050 Hz
  Audio format                         WAV
  Speed range                          0.5× to 2.0×
  Pitch range                          -0.5 to +0.5
  Default server address               `127.0.0.1:8000`

If the text exceeds the API request limit, the app splits it into
smaller chunks at sentence boundaries where possible, sends each chunk
for synthesis, and combines the returned WAV audio.

## Command-Line Options

``` bash
python3 text_to_voice.py --help
```

  -----------------------------------------------------------------------
  Option                              Description
  ----------------------------------- -----------------------------------
  `--port PORT`                       Choose the server port (default:
                                      `8000`).

  `--host HOST`                       Choose the host address (default:
                                      `127.0.0.1`).

  `--no-browser`                      Start the server without opening a
                                      browser automatically.

  `--version`                         Display the app version and exit.
  -----------------------------------------------------------------------

Example:

``` bash
python3 text_to_voice.py --port 8080 --no-browser
```

## Project Structure

``` text
.
├── text_to_voice.py   # Complete application: server, UI, API integration, and audio processing
└── README.md          # Project documentation
```

## Troubleshooting

-   **API key missing or rejected:** Check that the key is correct in
    the app's Settings panel or in `SARVAM_API_KEY`.
-   **Insufficient credits:** Check your Sarvam AI account balance and
    API access.
-   **Rate limit reached:** Wait briefly and try again.
-   **No audio generated:** Try a shorter text or another voice, and
    check your internet connection.
-   **Port unavailable:** Start the app with another port, for example
    `python3 text_to_voice.py --port 8080`.

## Acknowledgements

Developed during the **Sarvam AI Workshop at IIT Bombay**.

Speech generation is powered by [Sarvam AI](https://www.sarvam.ai/) and
its Bulbul Text-to-Speech API.

------------------------------------------------------------------------

*Version: 1.0.0*
