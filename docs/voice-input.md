# Voice input and output

For spoken Hermes replies, see [Read aloud in Hermes](#read-aloud-in-hermes).

## Voice input

FrostPi and the Hermes Webapp can record from your browser's microphone, transcribe through a selected
speech service, and insert the text into the current chat draft. You can edit the
text before sending it. Choosing a speech model does not change your chat model.

In Factory, open **Settings → Model Providers**, expand **Voice input**, enable it and choose:

- **Local speech server:** enter the host port, then **Find speech models**.
  For Gufo on port 8081, select its advertised ASR model.
- **OpenRouter** or **Hugging Face:** connect the provider in **Model Providers**
  first. Choose **Find speech models**, then select a transcription model.
  The provider's normal chat catalogue is separate.
- **Manual endpoint:** enter an OpenAI-compatible API base URL and model ID.
  For example, `http://localhost:8081/v1`. The service must accept multipart
  `POST /audio/transcriptions` and return JSON with a `text` field. This option
  does not attach a saved provider credential. Use a service that needs no key
  or a gateway that supplies its own authentication.

The model ID remains editable. If discovery is unavailable, or a local server
lists IDs without advertising speech capability, enter its speech model ID
manually. Discovery does not send audio or start a chat session.

Review and apply the settings. For local services, Factory uses its existing
host gateway; the entered port refers to the machine running Factory. Manual
HTTP loopback URLs use the same gateway. HTTPS services need a hostname reachable
from the inference container; HTTPS loopback tunnelling is not supported.

For read-only discovery from the CLI:

```sh
ai-sandbox-factory models speech --source local --port 8081 --json
ai-sandbox-factory models speech --source openrouter --json
ai-sandbox-factory models speech --source huggingface --json
ai-sandbox-factory models speech --source custom --url https://speech.example/v1 --json
```

These commands list models without changing a sandbox. The TUI and browser
settings use the same discovery and configuration rules. CLI settings updates
can supply `voice_input`, `voice_input_source`, `voice_input_port`,
`voice_input_url`, `voice_input_model` and `voice_input_language` in `options`.

## Dictate in Hermes

Choose **Hermes Webapp** under **Editor**. In a chat, click **Dictate** and
allow microphone access. Speak, then click **Turn off dictation**. Check the
text in the draft before you send it. Factory routes the audio through the
inference companion to your selected speech service. This setting controls
dictation. Live voice conversations use separate Hermes settings.

Hermes Mobile can send a recorded message as an M4A attachment. When the
app reports a failed transcription and local Qwen3-ASR is enabled, Factory
retries that recording through the selected local transcriber before chat
starts. Successful mobile transcripts pass through unchanged.

## Read aloud in Hermes

In the Factory web or terminal UI, choose **Hermes → Model Providers → Voice output**
during creation or in Settings. Enable voice output. Dictation is optional.

1. Choose **Local speech server** and enter its port on the Factory host, for
   example `8092`. For a remote server, forward its port to the Factory host first.
   To use **OpenRouter**, connect it under **Model Providers** and choose it here.
2. Select **Find speech output models** and choose a model. For local
   `qwen3-tts` Base, choose **English** or **Italian** under **Speech language**.
   The server uses its default speaker. For Kokoro select **Find voices**
   and choose a voice such as `af_heart`. You can also enter a voice ID manually.
3. In the web manager, **Test voice** requests a fixed sample from a local
   server for the selected language or voice. Press Play to hear it.
   **Test microphone** under Voice input shows the input level in your browser.
4. Review and apply. Open **Hermes Webapp**, hover over a completed reply and
   select **Read aloud**. Playback uses your browser's speakers. Configuring
   speech from a terminal does not give the sandbox access to host audio devices.

Local servers must support OpenAI-compatible `POST /v1/audio/speech` with
24 kHz mono PCM for streaming and WAV for whole replies. Discovery reads
`/v1/models` and `/props`. OpenRouter discovery lists endpoints advertising
PCM and MP3. Hosted synthesis sends text to OpenRouter and may incur charges.
The inference companion keeps the key. Copies retain the hosted model and
voice but require reconnecting the provider and enabling output again.

### One voice per Hermes sandbox

In the Hermes Webapp, choose **Settings → Appearance → Language → Italiano**.
Hermes saves personal preferences in the sandbox. Factory still supplies the
selected model and speech routes. The [Italian language pack](https://github.com/gradia64/hermes-lang-it-full)
covers most labels. Untranslated labels stay in English. This choice is independent
of the speech voice.

On a local llama.cpp server advertising `kokoro`, choose `af_heart` for English
or `if_sara` or `im_nicola` for Italian. For the two Italian voices, Factory
converts text to Italian phonemes with eSpeak NG inside the inference companion.
The voice stays fixed until you change it in Settings. It does not translate replies.

For a spoken conversation, enable both voice input and output and select
**Talk to Hermes**. For local chat models that require reasoning, Factory uses
the lowest supported voice effort advertised by the model at launch.

### Configure voice output from the CLI

```sh
ai-sandbox-factory models speech --source local --port 8092 --output
ai-sandbox-factory models speech --source local --port 8092 --voices kokoro
ai-sandbox-factory models speech --source openrouter --output
ai-sandbox-factory models speech --source openrouter --voices hexgrad/kokoro-82m
```

For an existing Hermes sandbox named `dev`, keep its other options when
changing the voice. This example uses `jq` and the IDs from local discovery.

```sh
ai-sandbox-factory show dev --section settings --json |
  jq '{options: (.options + {voice_output: true, voice_output_source: "local",
    voice_output_port: "8092", voice_output_model: "kokoro",
    voice_output_voice: "af_heart"})}' > voice.json
ai-sandbox-factory update dev --settings-file voice.json --preview
ai-sandbox-factory update dev --settings-file voice.json
```

For local Qwen3-TTS Base, use `"voice_output_model": "qwen3-tts"` and
`"voice_output_voice": "it"` for Italian or `"en"` for English. Factory sends
the language in the local server's `lang` field. The selection applies to
all speech in this sandbox and is independent of dictation and UI language.

Qwen3-TTS Base can change speaker between phrases. For a local llama.cpp
server that accepts `speaker_ref_b64`, you can supply a synthetic reference
on the Factory host. Place a short, clean WAV in the sandbox's state folder
under `inference/qwen3-tts-8092-it.wav`, changing the port and language to
match your settings. Use a standard 44-byte WAV header, mono 24 kHz, 16-bit
PCM, up to 10 seconds. Only use audio you have permission to use.

The inference companion sends the sample with each matching local synthesis
request. Remove it to use the server default again. The language preview
uses the server default, independently of any sandbox reference.

For hosted output, use `"openrouter"` as the source and the model and voice
IDs from OpenRouter discovery. Set `voice_output` to `false` to turn it off.

## Recording and service limits in FrostPi

Click the microphone beside the prompt. The waveform and timer show that
capture is active. Click the checkmark to finish and transcribe, or Cancel to
stop. Recording finishes automatically after ten minutes. In FrostPi settings,
`frostpi.voiceInput.maxRecordingSeconds` changes this duration.

A provider can enforce a shorter recording, upload-size or processing limit.
FrostPi shows its HTTP status and diagnostic and keeps the recording in the open
view for **Retry transcription** or **Discard recording**. A retry sends the
same recording again and may incur another charge. Closing the view releases
it. Factory streams audio to the selected service without applying the ordinary
buffered chat-request size limit.

Audio goes to the selected service when transcription starts. Factory keeps
hosted keys in its private inference companion, outside FrostPi and the editor
container. Public model discovery does not read or send those keys. Disconnecting
a provider used for voice input requires choosing another speech service or
turning voice input off first.

## Copying a sandbox

Copies keep the selected speech service and model, but do not copy provider
credentials. Hosted voice input is off in the copy until you connect that
provider in **Model Providers** and enable **Voice input**. The copy wizard and
CLI show this setup requirement. Local and credential-free manual endpoints
keep their enabled setting.

## Standalone FrostPi

Factory is optional. In FrostPi, run **FrostPi: Configure Voice Input** from the
VS Code command palette. It offers local discovery, hosted speech models and a
manual endpoint. Direct OpenRouter and Hugging Face transcription reuse Pi's
saved provider credential on the extension host. No separate FrostPi key store
is created. Machine-level settings select the destination; a workspace cannot
redirect microphone uploads. Factory configures the ordinary manual/gateway
mode so that managed keys stay in the companion.
