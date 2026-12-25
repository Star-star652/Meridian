/* Browser capture only. ASR and storage remain on the connected backend. */
(function (root, factory) {
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.AmbientBrowserAudio = api;
})(typeof globalThis !== "undefined" ? globalThis : this, function () {
  "use strict";
  const RATE = 16000;
  const MIN_SECONDS = 0.1;
  const MAX_SECONDS = 30;
  const MAX_QUEUE = 3;

  function join(chunks, length) {
    const result = new Float32Array(length); let offset = 0;
    for (const chunk of chunks) { result.set(chunk, offset); offset += chunk.length; }
    return result;
  }
  function encodeWav(samples) {
    if (samples.length < RATE * MIN_SECONDS || samples.length > RATE * MAX_SECONDS) throw new Error("录音长度应为 0.1 至 30 秒。");
    const buffer = new ArrayBuffer(44 + samples.length * 2); const view = new DataView(buffer);
    const text = (offset, value) => { for (let i = 0; i < value.length; i++) view.setUint8(offset + i, value.charCodeAt(i)); };
    text(0, "RIFF"); view.setUint32(4, 36 + samples.length * 2, true); text(8, "WAVE"); text(12, "fmt ");
    view.setUint32(16, 16, true); view.setUint16(20, 1, true); view.setUint16(22, 1, true);
    view.setUint32(24, RATE, true); view.setUint32(28, RATE * 2, true); view.setUint16(32, 2, true); view.setUint16(34, 16, true);
    text(36, "data"); view.setUint32(40, samples.length * 2, true);
    for (let i = 0; i < samples.length; i++) { const s = Math.max(-1, Math.min(1, Number.isFinite(samples[i]) ? samples[i] : 0)); view.setInt16(44 + i * 2, Math.round(s * (s < 0 ? 32768 : 32767)), true); }
    return buffer;
  }
  async function resample(samples, sampleRate) {
    if (sampleRate === RATE) return samples;
    const Offline = globalThis.OfflineAudioContext || globalThis.webkitOfflineAudioContext;
    if (!Offline) throw new Error("当前浏览器不支持音频重采样，请使用新版 Chrome、Edge 或 Safari。");
    const count = Math.round(samples.length * RATE / sampleRate);
    const context = new Offline(1, count, RATE);
    const buffer = context.createBuffer(1, samples.length, sampleRate); buffer.copyToChannel(samples, 0);
    const source = context.createBufferSource(); source.buffer = buffer; source.connect(context.destination); source.start();
    return (await context.startRendering()).getChannelData(0);
  }

  // Each sample belongs to exactly one segment. Mode switches flush the old
  // segment and discard pre-roll, so PTT never duplicates passive audio.
  class Segmenter {
    constructor(sampleRate, onSegment, options = {}) {
      this.rate = sampleRate; this.onSegment = onSegment;
      this.threshold = options.threshold ?? 0.012; this.mode = "passive";
      this.reset();
    }
    reset() { this.chunks = []; this.length = 0; this.silent = 0; this.voiced = false; this.start = null; this.pre = []; this.preLength = 0; }
    setMode(mode) { if (mode !== this.mode) { this.flush(); this.mode = mode; this.reset(); } }
    push(input, timestamp) {
      // Process fixed 20 ms windows regardless of browser/worklet buffer size.
      const size = Math.max(1, Math.round(this.rate * 0.02));
      for (let at = 0; at < input.length; at += size) this._frame(input.subarray(at, Math.min(input.length, at + size)), timestamp + at / this.rate * 1000);
    }
    _frame(frame, timestamp) {
      const rms = Math.sqrt(frame.reduce((sum, x) => sum + x * x, 0) / frame.length);
      const speech = rms >= this.threshold;
      if (this.mode === "passive" && !this.length && !speech) {
        this.pre.push({ samples: frame.slice(), timestamp }); this.preLength += frame.length;
        while (this.preLength > this.rate * 0.2 && this.pre.length > 1) this.preLength -= this.pre.shift().samples.length;
        return;
      }
      if (!this.length) {
        this.start = this.pre.length ? this.pre[0].timestamp : timestamp;
        for (const previous of this.pre) { this.chunks.push(previous.samples); this.length += previous.samples.length; }
        this.pre = []; this.preLength = 0;
      }
      // Exact hard cap, including unusual input buffer sizes/sample rates.
      let offset = 0;
      while (offset < frame.length) {
        const take = Math.min(frame.length - offset, Math.floor(this.rate * MAX_SECONDS) - this.length);
        if (!this.length) this.start = timestamp + offset / this.rate * 1000;
        this.chunks.push(frame.slice(offset, offset + take)); this.length += take;
        this.voiced ||= speech; this.silent = speech ? 0 : this.silent + take; offset += take;
        if (this.length >= this.rate * MAX_SECONDS) this.flush();
      }
      if (this.mode === "passive" && (this.silent >= this.rate || (this.length >= this.rate * 15 && this.silent >= this.rate * 0.2))) this.flush();
    }
    flush() {
      const count = this.length;
      const segment = this.voiced && count >= this.rate * MIN_SECONDS ? { samples: join(this.chunks, count), sampleRate: this.rate, mode: this.mode, recordedAt: new Date(this.start).toISOString() } : null;
      this.reset();
      if (segment) this.onSegment(segment);
      return !!segment;
    }
  }

  class UploadQueue {
    constructor({ upload, convert = resample, onState = () => {}, onError = () => {}, uuid = () => globalThis.crypto.randomUUID() }) {
      this.upload = upload; this.convert = convert; this.onState = onState; this.onError = onError; this.uuid = uuid;
      this.jobs = []; this.current = null; this.accepted = 0; this.generation = 0;
    }
    get count() { return this.jobs.length + (this.current ? 1 : 0); }
    enqueue(segment) {
      if (this.count >= MAX_QUEUE) { this.onError(new Error("上传队列已满，已停止录音。请检查隧道或网络，再重新开启；当前片段未上传。")); return false; }
      const job = { ...segment, requestId: this.uuid() };
      const passiveIndex = this.jobs.findIndex((queued) => queued.mode === "passive");
      if (segment.mode === "ptt" && passiveIndex >= 0) this.jobs.splice(passiveIndex, 0, job);
      else this.jobs.push(job);
      this.onState(); this._drain(); return true;
    }
    cancel() { this.generation++; this.jobs = []; if (this.current) this.current.abort.abort(); this.onState(); }
    async _drain() {
      if (this.current || !this.jobs.length) return;
      const job = this.jobs.shift(); const generation = this.generation;
      this.current = { job, abort: new AbortController() }; const signal = this.current.abort.signal; this.onState();
      try {
        // Conversion is inside the serial queue: slow resampling cannot reorder clips.
        const samples = await this.convert(job.samples, job.sampleRate);
        if (signal.aborted || generation !== this.generation) return;
        const wav = encodeWav(samples);
        const payload = { wav, mode: job.mode, recordedAt: job.recordedAt, requestId: job.requestId, signal };
        for (let attempt = 0; ; attempt++) {
          try { await this.upload(payload); break; }
          catch (error) {
            const retryable = !error.status || error.status === 408 || error.status >= 500;
            if (signal.aborted || attempt >= 1 || !retryable) throw error;
          }
        }
        if (!signal.aborted && generation === this.generation) this.accepted++;
      } catch (error) { if (!signal.aborted && generation === this.generation) { this.jobs = []; this.onError(error); } }
      finally { this.current = null; this.onState(); this._drain(); }
    }
  }

  function availability() {
    if (!globalThis.isSecureContext) return "麦克风需要安全连接。请通过 SSH 隧道打开 http://localhost:18000，或使用 HTTPS。";
    if (!globalThis.navigator?.mediaDevices?.getUserMedia || !globalThis.AudioWorkletNode || !(globalThis.AudioContext || globalThis.webkitAudioContext)) return "当前浏览器不支持网页采音，请使用新版 Chrome、Edge 或 Safari。";
    return "";
  }
  function microphoneError(error) {
    if (error?.name === "NotAllowedError" || error?.name === "SecurityError") return "尚未获得麦克风权限，请在浏览器地址栏允许本页使用麦克风后重试。";
    if (error?.name === "NotFoundError") return "没有找到本机麦克风，请检查电脑或 USB 麦克风连接。";
    if (error?.name === "NotReadableError") return "无法打开本机麦克风，可能被其他应用占用。";
    return error?.message || "本机麦克风无法启动。";
  }
  async function openCapture(onSamples, onEnded, signal, micId = "", openInput = null) {
    const unavailable = availability(); if (unavailable) throw new Error(unavailable);
    const Context = globalThis.AudioContext || globalThis.webkitAudioContext;
    const context = new Context(); let stream; let source; let worklet; let gain; let disposed = false;
    const close = () => { disposed = true; stream?.getTracks().forEach((track) => track.stop()); source?.disconnect(); worklet?.disconnect(); gain?.disconnect(); if (context.state !== "closed") context.close().catch(() => {}); };
    signal.addEventListener("abort", close, { once: true });
    try {
      // resume is initiated by the user's click, before awaiting the permission dialog.
      let resumeError;
      const resumed = context.resume().catch((error) => { resumeError = error; });
      const audio = { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true };
      stream = openInput ? await openInput("audioinput", micId, audio, signal)
        : await globalThis.navigator.mediaDevices.getUserMedia({ audio: micId ? { ...audio, deviceId: { exact: micId } } : audio, video: false });
      if (disposed || signal.aborted) { close(); return null; }
      await resumed;
      if (resumeError) throw resumeError;
      await context.audioWorklet.addModule("/static/audio-capture-worklet.js");
      if (disposed || signal.aborted) { close(); return null; }
      worklet = new globalThis.AudioWorkletNode(context, "ambient-audio-capture", { numberOfInputs: 1, numberOfOutputs: 1, outputChannelCount: [1] });
      const epoch = Date.now() - context.currentTime * 1000;
      worklet.port.onmessage = (event) => { if (!disposed) onSamples(event.data.samples, epoch + event.data.time * 1000, context.sampleRate); };
      source = context.createMediaStreamSource(stream); gain = context.createGain(); gain.gain.value = 0;
      source.connect(worklet); worklet.connect(gain); gain.connect(context.destination);
      stream.getAudioTracks().forEach((track) => track.addEventListener("ended", () => { if (!disposed) onEnded(new Error("本机麦克风已断开，录音已停止。")); }));
      context.addEventListener("statechange", () => { if (!disposed && context.state !== "running") onEnded(new Error("浏览器暂停了麦克风采集，请重新开启录音。")); });
      return { close, sampleRate: context.sampleRate, label: stream.getAudioTracks()[0]?.label };
    } catch (error) { close(); if (signal.aborted) return null; throw error; }
  }

  class Controller {
    constructor({ upload, onState = () => {}, capture = openCapture, convert, uuid, timers = globalThis }) {
      this.onState = onState; this.capture = capture; this.timers = timers;
      this.ambient = false; this.ptt = false; this.starting = false; this.error = ""; this.warning = "";
      this.resource = null; this.opening = null; this.segmenter = null; this.generation = 0; this.timeout = null;
      this.pttHadAudio = false;
      this.queue = new UploadQueue({ upload, convert, uuid, onState: () => this.emit(), onError: (error) => this.fail(error) });
    }
    snapshot() { return { ambient: this.ambient, ptt: this.ptt, starting: this.starting, recording: !!this.resource, queued: this.queue.count, accepted: this.queue.accepted, error: this.error, warning: this.warning }; }
    emit() { this.onState(this.snapshot()); }
    wanted() { return this.ambient || this.ptt; }
    async setAmbient(enabled) {
      this.ambient = enabled; this.error = ""; this.warning = "";
      if (enabled) await this.ensure();
      else if (!this.ptt) { this.segmenter?.flush(); this.release(); }
      this.emit();
    }
    async startPtt() {
      if (this.ptt) return;
      this.ptt = true; this.pttHadAudio = false; this.error = ""; this.warning = ""; this.segmenter?.setMode("ptt");
      this.emit(); await this.ensure();
      if (this.ptt && this.resource && !this.timeout) this.timeout = this.timers.setTimeout(() => { this.warning = "主动录音达到 60 秒，已自动停止。"; this.stopPtt(); }, 60000);
    }
    stopPtt() {
      if (!this.ptt) return;
      this.ptt = false; this.timers.clearTimeout(this.timeout); this.timeout = null;
      const submitted = this.segmenter?.flush();
      if (this.resource && !submitted && !this.pttHadAudio) this.warning ||= "没有可上传的语音片段（可能太短或全程静音）。";
      if (this.ambient && this.segmenter) this.segmenter.setMode("passive");
      else this.release();
      this.emit();
    }
    async ensure() {
      if (this.resource || !this.wanted()) return;
      if (this.opening) { await this.opening.promise; if (this.wanted() && !this.resource) return this.ensure(); return; }
      const generation = this.generation; const abort = new AbortController();
      this.starting = true; this.emit();
      const opening = { abort, promise: null }; this.opening = opening;
      opening.promise = (async () => {
        try {
          const resource = await this.capture((samples, timestamp, rate) => {
            if (generation !== this.generation || !this.wanted()) return;
            if (!this.segmenter) {
              this.segmenter = new Segmenter(rate, (segment) => { if (segment.mode === "ptt") this.pttHadAudio = true; this.queue.enqueue(segment); });
              this.segmenter.mode = this.ptt ? "ptt" : "passive";
            }
            this.segmenter.push(samples, timestamp);
          }, (error) => this.fail(error), abort.signal);
          if (!resource || generation !== this.generation || !this.wanted()) { resource?.close(); return; }
          this.resource = resource; this.captureAbort = abort;
        } catch (error) { if (!abort.signal.aborted) this.fail(error); }
        finally { if (this.opening === opening) { this.opening = null; this.starting = false; this.emit(); } }
      })();
      await opening.promise;
    }
    release() {
      this.generation++; this.opening?.abort.abort(); this.captureAbort?.abort(); this.captureAbort = null;
      this.resource?.close(); this.resource = null; this.starting = false;
      this.segmenter?.reset(); this.segmenter = null;
      this.timers.clearTimeout(this.timeout); this.timeout = null;
    }
    stop(reason = "页面已离开前台，录音已停止。未上传片段已丢弃。") {
      this.ambient = false; this.ptt = false; this.warning = reason;
      this.release(); this.queue.cancel(); this.emit();
    }
    fail(error) { this.error = microphoneError(error); this.ambient = false; this.ptt = false; this.release(); this.queue.cancel(); this.emit(); }
  }
  return { Controller, Segmenter, UploadQueue, encodeWav, resample, availability, openCapture, RATE, MAX_QUEUE };
});
