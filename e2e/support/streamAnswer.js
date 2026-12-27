/**
 * Answer chat requests with a slowly streamed answer, for checks made while it streams.
 *
 * The mock chat server's route.fulfill sends a whole response at once, so this replaces the
 * page's fetch for /chat/stream only, with a response that sends one paragraph every
 * `intervalMs`, after `statuses` "Thinking..." steps at the same pace. Call it before opening the page. Other requests still go to the mock server.
 * `lastFreeAnswer`: it uses up a logged-out visitor's free answers. The last paragraph is `End of streamed answer.`
 */
export async function streamAnswerSlowly(page, { paragraphs = 40, intervalMs = 100, statuses = 0, lastFreeAnswer = false } = {}) {
  await page.addInitScript(({ paragraphs, intervalMs, statuses, lastFreeAnswer }) => {
    const realFetch = window.fetch;
    window.fetch = (input, init) => {
      const url = String(input?.url ?? input);
      if (!url.includes('/chat/stream')) return realFetch(input, init);

      const { sessionId } = JSON.parse(init.body);
      const texts = Array.from({ length: paragraphs }, (_, i) => `Streamed paragraph ${i + 1}.\n\n`);
      texts.push('End of streamed answer.\n\n');
      const encoder = new TextEncoder();
      const body = new ReadableStream({
        async start(controller) {
          const send = (event, data) =>
            controller.enqueue(encoder.encode(`event: ${event}\ndata: ${JSON.stringify(data)}\n\n`));
          for (let i = 0; i < statuses; i += 1) {
            send('progress', { type: 'status', text: 'Thinking...' });
            await new Promise((resolve) => setTimeout(resolve, intervalMs));
          }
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
            ...(lastFreeAnswer && { anonResponsesRemaining: 0, anonMessagesSent: 1 }),
          });
          controller.close();
        },
      });
      return Promise.resolve(new Response(body, { status: 200, headers: { 'Content-Type': 'text/event-stream' } }));
    };
  }, { paragraphs, intervalMs, statuses, lastFreeAnswer });
}
