// Remove when https://github.com/anomalyco/opencode/issues/58323 is fixed.
// OpenCode's Chat Completions adapter truncates Mistral IDs to nine
// alphanumerics. Servers often give parallel calls the same long prefix.
// Rewrite only the outgoing history, keeping every result paired with its call.
function pairTools(event) {
  if (!event.model.providerID.startsWith('factory-') ||
      !/mistral|devstral|codestral|pixtral|mixtral/i.test(event.model.id)) return;
  const ids = new Map();
  event.messages = event.messages.map(message => ({
    ...message,
    content: message.content.map(part => {
      if (part.type !== 'tool-call' && part.type !== 'tool-result') return part;
      if (!ids.has(part.id)) ids.set(part.id, ids.size.toString(36).padStart(9, '0'));
      return {...part, id: ids.get(part.id)};
    }),
  }));
}

export default {
  id: 'factory-tool-ids',
  async setup(ctx) {
    for (const kind of ['context', 'compaction', 'generate', 'title']) {
      await ctx.session.hook(kind, pairTools);
    }
  },
};
