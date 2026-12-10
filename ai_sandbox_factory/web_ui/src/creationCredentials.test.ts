import { expect, it } from "vitest";
import {
	creationCredentialPayload,
	enterCreationCredential,
} from "./creationCredentials";
import type { Control, Values } from "./types";

it("retains editor password and TLS paths independently as their controls change", () => {
	const editor: Control = {
		id: "editor-connection",
		category: "editor-settings",
		label: "Browser connection",
		fields: [
			{
				key: "set_password",
				type: "checkbox",
				label: "Require a password",
				value: false,
			},
			{
				key: "password",
				type: "password",
				label: "New editor password",
				value: "",
				secret: true,
				depends: "set_password",
			},
			{ key: "tls", type: "checkbox", label: "Use HTTPS", value: false },
			{
				key: "certificate",
				type: "password",
				label: "Certificate",
				value: "",
				secret: true,
				depends: "tls",
			},
		],
	};
	const password = { set_password: true };
	const tls = { ...password, tls: true };
	let inputs = enterCreationCredential(
		{},
		editor,
		password,
		"password",
		"fixture password",
	);
	inputs = enterCreationCredential(
		inputs,
		editor,
		tls,
		"certificate",
		"/fixture/certificate",
	);
	const payload = (choices: Values) =>
		creationCredentialPayload(inputs, [editor], { [editor.id]: choices });
	expect(payload(tls)).toEqual({
		editor: { password: "fixture password" },
		editor_tls: { certificate: "/fixture/certificate" },
	});
	expect(payload(password)).toEqual({
		editor: { password: "fixture password" },
	});
	expect(payload({ tls: true })).toEqual({
		editor_tls: { certificate: "/fixture/certificate" },
	});
});

it("retains each private endpoint buffer and sends only the enabled recipient's value", () => {
	const azure: Control = {
		id: "hosted:azure",
		category: "models",
		label: "Azure / Foundry",
		fields: [
			{ key: "enabled", label: "Enable", type: "checkbox", value: false },
			{
				key: "endpoint",
				label: "Azure HTTPS endpoint",
				type: "text",
				value: "",
			},
			{
				key: "key",
				label: "API key",
				type: "password",
				value: "",
				secret: true,
				depends: "enabled",
			},
		],
	};
	const first = { enabled: true, endpoint: "https://first.example.test" };
	const second = { enabled: true, endpoint: "https://second.example.test" };
	let inputs = enterCreationCredential({}, azure, first, "key", "fixture one");
	inputs = enterCreationCredential(inputs, azure, second, "key", "fixture two");
	const payload = (choices: Values) =>
		creationCredentialPayload(inputs, [azure], { [azure.id]: choices });
	expect(payload(first)).toEqual({ hosted: { azure: "fixture one" } });
	expect(payload(second)).toEqual({ hosted: { azure: "fixture two" } });
	expect(payload({ ...second, enabled: false })).toEqual({});
});
