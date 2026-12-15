# Voice input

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
