// Register with OpenCode's native websearch tool so its approvals still apply.
export default {
  id: 'factory-searxng',
  async setup(ctx) {
    const endpoint = ctx.options.endpoint.replace(/\/+$/, '');
    await ctx.websearch.transform(editor => editor.add({
      id: 'searxng',
      name: 'SearXNG',
      async execute({query}, {signal} = {}) {
        const timeout = AbortSignal.timeout(15000);
        const url = new URL(endpoint + '/search');
        url.searchParams.set('q', query);
        url.searchParams.set('format', 'json');
        const response = await fetch(url, {
          signal: signal ? AbortSignal.any([signal, timeout]) : timeout,
          redirect: 'error',
          headers: {Accept: 'application/json'},
        });
        if (!response.ok) throw new Error('SearXNG returned HTTP ' + response.status);
        const data = await response.json();
        if (!Array.isArray(data?.results)) throw new Error('Expected JSON search results from SearXNG.');
        const {results, unresponsive_engines} = data;
        const hits = results.filter(row => typeof row?.url === 'string' && /^https?:\/\//i.test(row.url))
          .slice(0, 10).map(({url, title, content}) => ({
            url,
            title: typeof title === 'string' ? title : url,
            content: typeof content === 'string' ? content : '',
            time: {},
          }));
        if (!hits.length && (results.length || unresponsive_engines?.length)) {
          throw new Error('SearXNG returned no usable results. Check the search server.');
        }
        return hits;
      },
    }));
  },
};
