/**
 * Answer chat requests with a slowly streamed answer, for checks made while it streams.
 *
 * The mock chat server's route.fulfill sends a whole response at once, so this replaces the
 * page's fetch for /chat/stream only, with a response that sends one paragraph every
 * `intervalMs`. Call it before opening the page. Other requests still go to the mock server.
 * The first paragraph is a link, `A source`; the last is `End of streamed answer.`
 */
export async function streamAnswerSlowly(page, { paragraphs = 40, intervalMs = 100 } = {}) {
  await page.addInitScript(({ paragraphs, intervalMs }) => {
    const realFetch = window.fetch;
    window.fetch = (input, init) => {
      const url = String(input?.url ?? input);
      if (!url.includes('/chat/stream')) return realFetch(input, init);

      const { sessionId } = JSON.parse(init.body);
      const texts = Array.from({ length: paragraphs }, (_, i) => `Streamed paragraph ${i + 1}.\n\n`);
      texts[0] = '[A source](https://www.sefaria.org/Genesis.1)\n\n';
      texts.push('End of streamed answer.\n\n');
      const encoder = new TextEncoder();
      const body = new ReadableStream({
        async start(controller) {
          const send = (event, data) =>
            controller.enqueue(encoder.encode(`event: ${event}\ndata: ${JSON.stringify(data)}\n\n`));
          for (const text of texts) {
            send('partial', { text });
            await new Promise((resolve) => setTimeout(resolve, intervalMs));
          }
          send('message', {
            messageId: 'msg_streamed',
            sessionId,
            timestamp: new Date().toISOString(),
            markdown: texts.join(''),
            toolCalls: [],
            stats: {},
          });
          controller.close();
        },
      });
      return Promise.resolve(new Response(body, { status: 200, headers: { 'Content-Type': 'text/event-stream' } }));
    };
  }, { paragraphs, intervalMs });
}
