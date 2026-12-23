import test, { mock } from 'node:test';
import assert from 'node:assert/strict';
import { canMeter, loudness, openMeter } from '../src/lib/voiceLevel.js';

const desktop = (platform, extra = {}) => ({ userAgentData: { mobile: false, platform }, maxTouchPoints: 0, ...extra });

test('only desktop Chrome and Edge open a second stream beside recognition', () => {
  for (const platform of ['Windows', 'macOS', 'Linux', 'Chrome OS']) assert.equal(canMeter(desktop(platform)), true, platform);
  // Safari and Firefox say nothing about themselves this way
  assert.equal(canMeter({ maxTouchPoints: 0 }), false);
  assert.equal(canMeter({ userAgentData: { mobile: true, platform: 'Android' } }), false);
  assert.equal(canMeter(desktop('Android', { maxTouchPoints: 5 })), false);
  // An Android phone asking for desktop sites calls itself Linux, and has a touch screen
  assert.equal(canMeter(desktop('Linux', { maxTouchPoints: 5 })), false);
});

test('loudness is 0 in silence and near 1 for a raised voice', () => {
  assert.equal(loudness(new Float32Array(64)), 0);
  assert.equal(loudness(new Float32Array(64).fill(0.005)), 0);
  assert.ok(loudness(new Float32Array(64).fill(0.05)) > 0.2);
  assert.equal(loudness(new Float32Array(64).fill(0.5)), 1);
});

function fakes({ permission = 'granted', fail = false } = {}) {
  const made = { asked: 0, tracks: 0, contexts: 0, loud: 0.3 };
  const nav = desktop('Windows', {
    permissions: { query: async () => ({ state: permission }) },
    mediaDevices: {
      getUserMedia: async () => {
        made.asked += 1;
        if (fail) throw new Error('busy');
        made.tracks += 1;
        const track = { muted: false, stop: () => { made.tracks -= 1; } };
        return { getTracks: () => [track] };
      },
    },
  });
  class Context {
    state = 'running';
    constructor() { made.contexts += 1; }
    createAnalyser() { return { fftSize: 0, getFloatTimeDomainData: (a) => a.fill(made.loud) }; }
    createMediaStreamSource() { return { connect() {} }; }
    async resume() {}
    async close() { made.contexts -= 1; }
  }
  return { made, options: { nav, Context } };
}

const settle = async () => { for (let i = 0; i < 5; i += 1) await Promise.resolve(); };

test('it reports the level, and closing ends the stream and the context', async () => {
  mock.timers.enable({ apis: ['setInterval'] });
  const { made, options } = fakes();
  const levels = [];
  const close = openMeter((level) => levels.push(level), options);
  await settle();
  mock.timers.tick(200);
  assert.equal(levels.at(-1), 1);
  close();
  assert.deepEqual([made.tracks, made.contexts], [0, 0]);
  const count = levels.length;
  mock.timers.tick(200);
  assert.equal(levels.length, count);
  mock.timers.reset();
});

test('closed while the stream is still opening: it is stopped as it arrives', async () => {
  const { made, options } = fakes();
  openMeter(() => {}, options)();
  await settle();
  assert.deepEqual([made.tracks, made.contexts], [0, 0]);
});

test('without the permission already given it asks for nothing', async () => {
  const { made, options } = fakes({ permission: 'prompt' });
  openMeter(() => {}, options);
  await settle();
  assert.equal(made.asked, 0);
});

test('a stream that fails says there is no level, and throws nothing', async () => {
  const { made, options } = fakes({ fail: true });
  const levels = [];
  openMeter((level) => levels.push(level), options);
  await settle();
  assert.deepEqual(levels, [null]);
  assert.equal(made.contexts, 0);
});
