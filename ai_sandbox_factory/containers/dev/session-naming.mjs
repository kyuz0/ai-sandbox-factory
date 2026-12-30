import { readFile } from 'node:fs/promises';
import { parseSessionNamingConfig, resolveSessionNamingConfig, sessionNamingAgentDir, sessionNamingConfigPath } from './config.ts';
import { registerSessionNaming } from './extensions/index.ts';

// The upstream loader fills missing fields with its own defaults. Apply ours
// before resolving explicit file and environment overrides, even on saved homes.
async function loadConfig() {
  let file = {};
  try {
    file = JSON.parse(await readFile(sessionNamingConfigPath(sessionNamingAgentDir()), 'utf8'));
  } catch (error) {
    if (error.code !== 'ENOENT') throw error;
  }
  const override = process.env.PI_WEB_SESSION_NAMING;
  return resolveSessionNamingConfig(
    { thinkingLevel: 'off', maxTokens: 128, ...parseSessionNamingConfig(file) },
    override === undefined ? {} : JSON.parse(override),
  );
}

export default function sessionNaming(pi) {
  registerSessionNaming(pi, {
    loadConfig,
    // Naming falls back to the prompt. Keep raw provider errors out of editor logs.
    warn: () => {},
  });
  // FrostPi uses Pi's title notification to update a chat that is already open.
  pi.on('session_info_changed', ({ name }, ctx) => {
    if (name) ctx.ui.setTitle(name);
  });
}
