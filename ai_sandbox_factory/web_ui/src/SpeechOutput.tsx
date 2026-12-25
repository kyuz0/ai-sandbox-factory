import { type ReactNode, useEffect, useId, useRef, useState } from "react";
import { api } from "./api";
import { ModelDiscovery } from "./ModelDiscovery";
import type { Values } from "./types";
import { useActionError } from "./useActionError";

export function SpeechOutput({
	values,
	render,
	change,
}: {
	values: Values;
	render: (...keys: string[]) => ReactNode;
	change: (key: string, id: string) => void;
}) {
	const source = String(values.voice_output_source || "local");
	const local = source === "local";
	const port = local ? String(values.voice_output_port || "").trim() : "";
	const model = String(values.voice_output_model || "").trim();
	const languageId = useId();
	const language = local && model === "qwen3-tts";
	const saved = String(values.voice_output_voice || "").trim();
	const voice = language && !["en", "it"].includes(saved) ? "" : saved;
	const find = (model: string) =>
		api<{ models: string[] }>("/api/voice/output", { source, port, model });
	return (
		<div className="voice-settings">
			<div className="speech-endpoint">
				{render("voice_output_source", "voice_output_port")}
			</div>
			<ModelDiscovery
				kind="speech output"
				scopeKey={JSON.stringify([source, port])}
				selected={model}
				disabled={local && !port}
				help={
					local
						? "Use a local server with WAV and 24 kHz PCM support. Enter the port to find models."
						: "Connect OpenRouter in Model providers. Playback sends reply text to OpenRouter and may incur charges. Discovery lists MP3 and PCM compatible models."
				}
				discover={() => find("")}
				onSelect={(id) => change("voice_output_model", id)}
			>
				{render("voice_output_model")}
			</ModelDiscovery>
			{language ? (
				<div
					className="field"
					data-field="voice_output_voice"
					data-field-type="select"
				>
					<label htmlFor={languageId}>Speech language</label>
					<select
						id={languageId}
						aria-describedby={languageId + "-help"}
						value={voice}
						onChange={(event) =>
							change("voice_output_voice", event.target.value)
						}
					>
						<option value="" disabled>
							Choose a language
						</option>
						<option value="en">English</option>
						<option value="it">Italian</option>
					</select>
					<p className="field-help" id={languageId + "-help"}>
						The preview uses the server’s default speaker.
					</p>
				</div>
			) : (
				<ModelDiscovery
					kind="voice"
					scopeKey={JSON.stringify([source, port, model])}
					selected={voice}
					disabled={(local && !port) || !model}
					help="Choose one voice for this sandbox. For local Kokoro, use af_heart for English or if_sara for Italian."
					discover={() => find(model)}
					onSelect={(id) => change("voice_output_voice", id)}
				>
					{render("voice_output_voice")}
				</ModelDiscovery>
			)}
			{local ? (
				<VoiceTest
					key={JSON.stringify([port, model, voice])}
					port={port}
					model={model}
					voice={voice}
				/>
			) : null}
		</div>
	);
}

function VoiceTest({
	port,
	model,
	voice,
}: {
	port: string;
	model: string;
	voice: string;
}) {
	const italian =
		(model === "qwen3-tts" && voice === "it") ||
		(model.toLowerCase() === "kokoro" &&
			["if_sara", "im_nicola"].includes(voice));
	const sample = italian
		? "Ciao, questa è una prova della voce italiana."
		: "Hello, this is a voice test from Hermes.";
	const [audio, setAudio] = useState("");
	const [busy, setBusy] = useState(false);
	const [error, setError, ref] = useActionError<HTMLParagraphElement>();
	async function test() {
		setBusy(true);
		setError("");
		setAudio("");
		try {
			const result = await api<{ audio: string }>("/api/voice/preview", {
				port,
				model,
				voice,
			});
			setAudio(result.audio);
		} catch (e) {
			setError(String(e));
		} finally {
			setBusy(false);
		}
	}
	return (
		<div className="voice-test">
			<button
				type="button"
				disabled={busy || !port || !model || !voice}
				onClick={test}
			>
				{busy ? "Testing voice…" : "Test voice"}
			</button>
			<p className="field-help">
				Generate a short sample with the selected local speech settings.
			</p>
			{error ? (
				<p role="alert" className="error action-error" tabIndex={-1} ref={ref}>
					{error}
				</p>
			) : null}
			{audio ? (
				<>
					<audio controls aria-label="Voice sample" src={audio}>
						<track
							kind="captions"
							srcLang={italian ? "it" : "en"}
							label={italian ? "Italian" : "English"}
							src={`data:text/vtt;charset=utf-8,WEBVTT%0A%0A00%3A00.000%20--%3E%2000%3A30.000%0A${encodeURIComponent(sample)}%0A`}
						/>
					</audio>
					<p className="field-help">“{sample}”</p>
				</>
			) : null}
		</div>
	);
}

export function MicrophoneTest() {
	const [running, setRunning] = useState(false);
	const [error, setError, ref] = useActionError<HTMLParagraphElement>();
	const meter = useRef<HTMLMeterElement>(null);
	useEffect(() => {
		if (!running) return;
		let active = true;
		let frame = 0;
		let stream: MediaStream | undefined;
		let context: AudioContext | undefined;
		const timer = window.setTimeout(() => setRunning(false), 10000);
		async function start() {
			const mic = await navigator.mediaDevices.getUserMedia({ audio: true });
			if (!active) {
				for (const track of mic.getTracks()) track.stop();
				return;
			}
			stream = mic;
			context = new AudioContext();
			const node = context.createAnalyser();
			context.createMediaStreamSource(stream).connect(node);
			const bytes = new Uint8Array(node.fftSize);
			function update() {
				node.getByteTimeDomainData(bytes);
				if (meter.current)
					meter.current.value = Math.max(...bytes) - Math.min(...bytes);
				frame = requestAnimationFrame(update);
			}
			update();
		}
		start().catch(() => {
			if (active) {
				setRunning(false);
				setError(
					"Could not use the microphone. Check the browser permission and audio input.",
				);
			}
		});
		return () => {
			active = false;
			clearTimeout(timer);
			cancelAnimationFrame(frame);
			for (const track of stream?.getTracks() ?? []) track.stop();
			void context?.close();
		};
	}, [running, setError]);
	return (
		<div className="voice-test">
			<button
				type="button"
				onClick={() => {
					setError("");
					setRunning(!running);
				}}
			>
				{running ? "Stop microphone test" : "Test microphone"}
			</button>
			{running ? (
				<meter ref={meter} max="255" aria-label="Microphone level" />
			) : null}
			<p className="field-help">
				Check the input level for 10 seconds. Audio stays in this browser.
			</p>
			{error ? (
				<p role="alert" className="error action-error" tabIndex={-1} ref={ref}>
					{error}
				</p>
			) : null}
		</div>
	);
}
