// Report the installed client's search tools without sending a model request.
export default function checkPiWebTools(pi) {
  pi.on('session_start', () => {
    const names = ['web_search', 'source_check', 'fetch_content', 'get_search_content'];
    const webTools = pi.getActiveTools().filter(name => names.includes(name)).sort();
    const websearch = pi.getCommands().some(command => command.name === 'websearch');
    console.log(JSON.stringify({ webTools, websearch }));
  });
}
