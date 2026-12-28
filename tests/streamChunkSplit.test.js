import test from 'node:test';
import assert from 'node:assert/strict';
import { sendMessageStream } from '../src/lib/api.js';

function chunkedResponse(chunks) {
  const encoder = new TextEncoder();
  return new Response(
    new ReadableStream({
      start(controller) {
        chunks.forEach((chunk) => controller.enqueue(encoder.encode(chunk)));
        controller.close();
      }
    }),
    { headers: { 'Content-Type': 'text/event-stream' } }
  );
}

async function run(chunks) {
  const original = globalThis.fetch;
  globalThis.window = { location: { href: 'https://www.sefaria.org/texts' } };
  globalThis.fetch = async () => chunkedResponse(chunks);
  const partials = [];
  try {
    const result = await sendMessageStream(
      '/api', 'u', 's', 'question',
      { onPartial: (text) => partials.push(text) },
      {}, '', false, false,
      { messageId: 'm', timestamp: new Date().toISOString() },
      'en'
    );
    return { result, partials };
  } finally {
    globalThis.fetch = original;
    delete globalThis.window;
  }
}

const MESSAGE =
  'event: message\ndata: {"messageId":"m1","sessionId":"s","timestamp":"2024-01-01T00:00:00Z","markdown":"Hello world"}\n\n';

test('an event split in the middle of its data line is still parsed', async () => {
  const { result, partials } = await run([
    'event: partial\ndata: {"text":"Hel',
    'lo "}\n\n' + MESSAGE
  ]);
  assert.deepEqual(partials, ['Hello ']);
  assert.equal(result.markdown, 'Hello world');
});

test('an event line and its data line arriving in different chunks are paired', async () => {
  const { result, partials } = await run([
    'event: partial\n',
    'data: {"text":"Hi"}\n\n',
    'event: message\n',
    'data: {"messageId":"m1","sessionId":"s","timestamp":"2024-01-01T00:00:00Z","markdown":"Hi"}\n\n'
  ]);
  assert.deepEqual(partials, ['Hi']);
  assert.equal(result.markdown, 'Hi');
});

test('a stream fed one character at a time is parsed', async () => {
  const sse = 'event: partial\ndata: {"text":"x"}\n\n' + MESSAGE;
  const { result, partials } = await run([...sse]);
  assert.deepEqual(partials, ['x']);
  assert.equal(result.markdown, 'Hello world');
});

test('CRLF line endings are parsed like LF', async () => {
  const sse = 'event: partial\r\ndata: {"text":"x"}\r\n\r\n' + MESSAGE.replace(/\n/g, '\r\n');
  const { result, partials } = await run([sse]);
  assert.deepEqual(partials, ['x']);
  assert.equal(result.markdown, 'Hello world');
});
