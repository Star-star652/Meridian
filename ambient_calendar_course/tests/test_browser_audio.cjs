"use strict";
// Deterministic browser-capture logic tests. No microphone, account or network.
const assert = require("node:assert/strict");
const { Controller, Segmenter, UploadQueue, encodeWav, resample, openCapture, RATE } = require("../ambient_calendar/static/browser-audio.js");
let passed = 0;
async function test(name, fn) { await fn(); passed++; console.log(`PASS: ${name}`); }
const samples = (seconds, value = 0.2, rate = RATE) => new Float32Array(Math.round(seconds * rate)).fill(value);
const segment = (mode = "passive", value = 0.2) => ({ samples: samples(0.2, value), sampleRate: RATE, mode, recordedAt: "2026-11-17T01:00:00.000Z" });
const tick = () => new Promise((resolve) => setImmediate(resolve));
async function idle(queue) { for (let i = 0; queue.count && i < 30; i++) await tick(); assert.equal(queue.count, 0, "Queue must settle"); }
const deferred = () => { let resolve; const promise = new Promise((done) => { resolve = done; }); return { promise, resolve }; };
const uuidFactory = () => { let n = 0; return () => `00000000-0000-4000-8000-${String(++n).padStart(12, "0")}`; };
const timers = () => {
  const callbacks = new Map(); let n = 0;
  return { callbacks, setTimeout(fn, delay) { callbacks.set(++n, { fn, delay }); return n; }, clearTimeout(id) { callbacks.delete(id); } };
};
function harness(options = {}) {
  const uploads = []; let feed; let signal; let closed = 0;
  const clock = timers();
  const controller = new Controller({
    upload: async (job) => { uploads.push(job); }, convert: async (pcm) => pcm, uuid: uuidFactory(), timers: clock,
    capture: async (onData, onEnded, abort) => { feed = onData; signal = abort; return { sampleRate: RATE, close() { closed++; } }; },
    ...options,
  });
  return { controller, uploads, clock, feed: (...args) => feed(...args), get closed() { return closed; }, get signal() { return signal; } };
}

(async () => {
  await test("WAV header is PCM16 / mono / 16 kHz, clamps samples and stays below 1 MiB", () => {
    const pcm = samples(0.1); pcm.set([-2, 2, NaN, -0.5, 0.5]);
    const wav = encodeWav(pcm); const view = new DataView(wav);
    assert.equal(Buffer.from(wav).toString("ascii", 0, 4), "RIFF");
    assert.equal(view.getUint16(20, true), 1); assert.equal(view.getUint16(22, true), 1);
    assert.equal(view.getUint32(24, true), 16000); assert.equal(view.getUint16(34, true), 16);
    assert.equal(view.getUint32(40, true), pcm.length * 2);
    assert.deepEqual(Array.from({ length: 5 }, (_, i) => view.getInt16(44 + i * 2, true)), [-32768, 32767, 0, -16384, 16384]);
    assert.equal(encodeWav(samples(30)).byteLength, 960044);
    assert.throws(() => encodeWav(samples(0.099))); assert.throws(() => encodeWav(samples(30.001)));
  });
  await test("silence alone never uploads in passive or PTT mode", () => {
    const clips = []; const splitter = new Segmenter(RATE, (clip) => clips.push(clip));
    splitter.push(samples(35, 0), 100000); splitter.flush(); splitter.setMode("ptt");
    splitter.push(samples(31, 0), 200000); splitter.flush(); assert.equal(clips.length, 0);
  });
  await test("passive speech closes after one second of silence and retains bounded pre-roll", () => {
    const clips = []; const splitter = new Segmenter(RATE, (clip) => clips.push(clip));
    splitter.push(samples(10, 0), 0); splitter.push(samples(0.5), 10000); splitter.push(samples(1, 0), 10500);
    assert.equal(clips.length, 1); assert.equal(clips[0].samples.length, RATE * 1.7);
    assert.equal(clips[0].recordedAt, new Date(9800).toISOString());
  });
  await test("15-second target uses a short pause; exact hard cap is 30 seconds at 48 kHz", () => {
    const clips = []; const splitter = new Segmenter(48000, (clip) => clips.push(clip));
    splitter.push(samples(15, 0.2, 48000), 0); splitter.push(samples(0.2, 0, 48000), 15000);
    assert.equal(clips.length, 1); assert.equal(clips[0].samples.length, 48000 * 15.2);
    splitter.push(samples(30.3, 0.2, 48000), 20000); splitter.flush();
    assert.deepEqual(clips.slice(1).map((clip) => clip.samples.length), [48000 * 30, 48000 * 0.3]);
    assert.equal(clips[2].recordedAt, new Date(50000).toISOString());
  });
  await test("mode transitions partition samples without passive/PTT duplication", () => {
    const clips = []; const splitter = new Segmenter(RATE, (clip) => clips.push(clip));
    splitter.push(samples(0.3, 0.1), 0); splitter.setMode("ptt");
    splitter.push(samples(0.5, 0.2), 300); splitter.setMode("passive");
    splitter.push(samples(0.2, 0.3), 800); splitter.flush();
    assert.deepEqual(clips.map((clip) => clip.mode), ["passive", "ptt", "passive"]);
    assert.equal(clips.reduce((sum, clip) => sum + clip.samples.length, 0), RATE);
    assert.deepEqual(clips.map((clip) => clip.recordedAt), [0, 300, 800].map((ms) => new Date(ms).toISOString()));
  });
  await test("a PTT shorter than 0.1 seconds creates no upload", async () => {
    const h = harness(); await h.controller.startPtt(); h.feed(samples(0.08), 0, RATE); h.controller.stopPtt(); await tick();
    assert.equal(h.uploads.length, 0); assert.equal(h.closed, 1); assert.match(h.controller.snapshot().warning, /太短/);
  });
  await test("permission resolved after release cannot start recording", async () => {
    const permission = deferred(); let closed = 0; let abortSignal;
    const h = harness({ capture: async (_feed, _end, signal) => { abortSignal = signal; return permission.promise; } });
    const starting = h.controller.startPtt(); assert.equal(h.controller.snapshot().starting, true);
    h.controller.stopPtt(); assert.equal(abortSignal.aborted, true);
    permission.resolve({ close() { closed++; }, sampleRate: RATE }); await starting;
    assert.equal(h.controller.snapshot().recording, false); assert.equal(h.controller.snapshot().ptt, false);
    assert.equal(closed, 1); assert.equal(h.clock.callbacks.size, 0);
  });
  await test("hidden/pagehide stop releases capture, drops partial audio and ignores stale callbacks", async () => {
    const h = harness(); await h.controller.setAmbient(true); h.feed(samples(0.4), 0, RATE);
    h.controller.stop(); h.feed(samples(1), 400, RATE); await tick();
    assert.equal(h.closed, 1); assert.equal(h.signal.aborted, true); assert.equal(h.uploads.length, 0);
    assert.equal(h.controller.snapshot().ambient, false); assert.equal(h.controller.snapshot().recording, false);
  });
  await test("PTT preserves one microphone stream and restores prior passive mode", async () => {
    let opens = 0; let feed; let closed = 0;
    const h = harness({ capture: async (onData) => { opens++; feed = onData; return { close() { closed++; }, sampleRate: RATE }; } });
    await h.controller.setAmbient(true); feed(samples(0.2, 0.1), 0, RATE); await h.controller.startPtt();
    feed(samples(0.3, 0.2), 200, RATE); h.controller.stopPtt(); await idle(h.controller.queue);
    feed(samples(0.2, 0.3), 500, RATE); await h.controller.setAmbient(false); await idle(h.controller.queue);
    assert.equal(opens, 1); assert.equal(closed, 1);
    assert.deepEqual(h.uploads.map((job) => job.mode), ["passive", "ptt", "passive"]);
  });
  await test("PTT timeout is 60 seconds and releases microphone when ambient is off", async () => {
    const h = harness(); await h.controller.startPtt(); h.feed(samples(0.2), 0, RATE);
    const timer = [...h.clock.callbacks.values()][0]; assert.equal(timer.delay, 60000); timer.fn(); await idle(h.controller.queue);
    assert.equal(h.closed, 1); assert.equal(h.controller.snapshot().ptt, false); assert.match(h.controller.snapshot().warning, /60 秒/);
  });
  await test("network retry preserves request ID and exact WAV bytes and stops at one retry", async () => {
    const calls = []; let failures = 0;
    const queue = new UploadQueue({ uuid: uuidFactory(), convert: async (pcm) => pcm, upload: async (job) => { calls.push(job); if (!failures++) throw new Error("network"); } });
    queue.enqueue(segment()); await idle(queue);
    assert.equal(calls.length, 2); assert.equal(calls[0].requestId, calls[1].requestId); assert.equal(calls[0].wav, calls[1].wav);
    assert.equal(queue.accepted, 1);
    let attempts = 0; let reported = 0;
    const failing = new UploadQueue({ uuid: uuidFactory(), convert: async (pcm) => pcm, upload: async () => { attempts++; throw new Error("offline"); }, onError: () => reported++ });
    failing.enqueue(segment()); await idle(failing); assert.equal(attempts, 2); assert.equal(reported, 1);
  });
  await test("401, 409, 422 and 429 are never automatically retried", async () => {
    for (const status of [401, 409, 422, 429]) {
      let calls = 0; let failure;
      const queue = new UploadQueue({ uuid: uuidFactory(), convert: async (pcm) => pcm, upload: async () => { calls++; throw Object.assign(new Error("rejected"), { status }); }, onError: (error) => { failure = error; } });
      queue.enqueue(segment()); await idle(queue); assert.equal(calls, 1); assert.equal(failure.status, status);
    }
  });
  await test("serial conversion cannot reorder clips; queued PTT has priority over queued passive", async () => {
    const conversion = deferred(); const order = []; let converted = 0;
    const queue = new UploadQueue({ uuid: uuidFactory(), convert: async (pcm) => { if (++converted === 1) await conversion.promise; return pcm; }, upload: async (job) => { order.push(job.requestId); } });
    queue.enqueue(segment()); queue.enqueue(segment()); queue.enqueue(segment("ptt"));
    assert.equal(converted, 1); conversion.resolve(); await idle(queue);
    assert.deepEqual(order.map((id) => Number(id.slice(-2))), [1, 3, 2]);
  });
  await test("bounded queue rejects a fourth clip and canceled conversion never uploads", async () => {
    const conversion = deferred(); let uploads = 0; let failures = 0;
    const queue = new UploadQueue({ uuid: uuidFactory(), convert: async (pcm) => { await conversion.promise; return pcm; }, upload: async () => { uploads++; }, onError: () => { failures++; } });
    assert.equal(queue.enqueue(segment()), true); assert.equal(queue.enqueue(segment()), true); assert.equal(queue.enqueue(segment()), true);
    assert.equal(queue.enqueue(segment()), false); assert.equal(queue.count, 3); assert.equal(failures, 1);
    queue.cancel(); conversion.resolve(); await idle(queue); assert.equal(uploads, 0);
  });
  await test("resampling uses the microphone's actual rate and requests exactly 16 kHz output", async () => {
    const original = Object.getOwnPropertyDescriptor(globalThis, "OfflineAudioContext"); let observed;
    class Offline {
      constructor(channels, length, rate) { observed = { channels, length, rate }; this.destination = {}; }
      createBuffer(channels, length, rate) { observed.inputRate = rate; observed.inputLength = length; return { copyToChannel(pcm, channel) { observed.channel = channel; observed.samples = pcm; } }; }
      createBufferSource() { return { connect() {}, start() {} }; }
      async startRendering() { return { getChannelData: () => new Float32Array(observed.length) }; }
    }
    Object.defineProperty(globalThis, "OfflineAudioContext", { value: Offline, configurable: true });
    try {
      const input = samples(0.7, 0.2, 44100); const output = await resample(input, 44100);
      assert.equal(observed.inputRate, 44100); assert.equal(observed.inputLength, 30870);
      assert.equal(observed.rate, 16000); assert.equal(observed.channels, 1); assert.equal(output.length, 11200);
      assert.equal(observed.samples, input);
    } finally { if (original) Object.defineProperty(globalThis, "OfflineAudioContext", original); else delete globalThis.OfflineAudioContext; }
  });
  await test("canceling during permission handles resume rejection and closes the late stream", async () => {
    const names = ["AudioContext", "AudioWorkletNode", "navigator", "isSecureContext"];
    const original = Object.fromEntries(names.map((name) => [name, Object.getOwnPropertyDescriptor(globalThis, name)]));
    const permission = deferred(); let rejectResume; let stopped = 0; const unhandled = [];
    class Context {
      constructor() { this.state = "suspended"; }
      resume() { return new Promise((_resolve, reject) => { rejectResume = reject; }); }
      close() { this.state = "closed"; rejectResume?.(new Error("closed during permission")); return Promise.resolve(); }
    }
    const fake = { AudioContext: Context, AudioWorkletNode: class {}, navigator: { mediaDevices: { getUserMedia: () => permission.promise } }, isSecureContext: true };
    for (const name of names) Object.defineProperty(globalThis, name, { value: fake[name], configurable: true });
    const onUnhandled = (error) => unhandled.push(error); process.on("unhandledRejection", onUnhandled);
    try {
      const abort = new AbortController(); const opened = openCapture(() => {}, () => {}, abort.signal);
      abort.abort(); await tick();
      permission.resolve({ getTracks: () => [{ stop() { stopped++; } }] });
      assert.equal(await opened, null); await tick(); assert.equal(unhandled.length, 0); assert.equal(stopped, 1);
    } finally {
      process.removeListener("unhandledRejection", onUnhandled);
      for (const name of names) { if (original[name]) Object.defineProperty(globalThis, name, original[name]); else delete globalThis[name]; }
    }
  });
  console.log(`${passed} focused browser-audio checks passed. Real permissions, AudioWorklet capture, resampling quality and live tunnel upload still require browser/device verification.`);
})().catch((error) => { console.error(error); process.exitCode = 1; });
