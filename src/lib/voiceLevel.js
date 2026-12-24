/**
 * How loud the voice is, for the wave shown while dictating. It opens a microphone stream of
 * its own beside the browser's recognizer, and keeps nothing: each sample becomes one number.
 */

// A second capture harms recognition on phones: Android gives the microphone to one app at a
// time (developer.android.com/media/platform/sharing-audio-input), and on iOS the second track
// is reported muted (bugs.webkit.org/show_bug.cgi?id=321436). So: desktop Chrome and Edge only,
// which are the browsers that have userAgentData. Others get the recognizer's own events.
export function canMeter(nav = globalThis.navigator) {
  const data = nav?.userAgentData;
  if (!data || data.mobile) return false;
  if (['Windows', 'macOS', 'Chrome OS', 'Chromium OS'].includes(data.platform)) return true;
  // An Android phone asking for desktop sites says it is Linux
  return data.platform === 'Linux' && !nav.maxTouchPoints;
}

// Root mean square below this is the room, not a voice.
const ROOM = 0.01;

/** 0 (silence) to 1. */
export function loudness(samples) {
  let sum = 0;
  for (const sample of samples) sum += sample * sample;
  return Math.min(1, Math.max(0, (Math.sqrt(sum / samples.length) - ROOM) * 8));
}

/**
 * Report the level to `onLevel` until the returned function is called; null means there is no
 * level to be had. It never throws: the wave is not worth breaking dictation for.
 */
export function openMeter(onLevel, { nav = globalThis.navigator, Context = globalThis.AudioContext, every = 80 } = {}) {
  let closed = false;
  let stream = null;
  let context = null;
  let timer = null;
  const stopTracks = (of) => of?.getTracks().forEach((track) => track.stop());

  function close() {
    closed = true;
    clearInterval(timer);
    stopTracks(stream);
    context?.close()?.catch(() => {});
    stream = context = null;
  }

  async function open() {
    if (!canMeter(nav) || !Context) return;
    // Only with the permission already given: the wave never puts a question to the person
    const permission = await nav.permissions.query({ name: 'microphone' });
    if (closed || permission.state !== 'granted') return;
    const opened = await nav.mediaDevices.getUserMedia({ audio: true });
    // Listening may have ended while the stream was opening
    if (closed) return stopTracks(opened);
    stream = opened;
    context = new Context();
    const analyser = context.createAnalyser();
    analyser.fftSize = 1024;
    context.createMediaStreamSource(stream).connect(analyser);
    context.resume()?.catch(() => {});
    const samples = new Float32Array(1024);
    timer = setInterval(() => {
      // A suspended context or a muted track reads as silence, which it is not
      if (context.state !== 'running' || stream.getTracks()[0].muted) return onLevel(null);
      analyser.getFloatTimeDomainData(samples);
      onLevel(loudness(samples));
    }, every);
  }

  open().catch(() => {
    if (closed) return;
    close();
    onLevel(null);
  });
  return close;
}
