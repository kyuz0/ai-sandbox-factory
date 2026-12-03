import {requestAvailable, requestDescriptor, callRequest} from '/opt/cli-tools/request-tool.mjs';

export default function registerSettingsRequest(pi) {
  if (!requestAvailable()) return;
  const {inputSchema, ...descriptor} = requestDescriptor();
  pi.registerTool({
    ...descriptor,
    label: 'Request sandbox settings',
    parameters: inputSchema,
    async execute(_id, args, signal) {
      try {
        return {content: [{type: 'text', text: JSON.stringify(await callRequest(args, signal))}]};
      } catch (error) {
        return {isError: true, content: [{type: 'text', text: error.message}]};
      }
    },
  });
}
