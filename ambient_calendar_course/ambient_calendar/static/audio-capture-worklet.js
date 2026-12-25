/* Runs in the browser audio thread; never sends audio anywhere itself. */
class AmbientAudioCapture extends AudioWorkletProcessor {
  constructor() { super(); this.buffer = new Float32Array(1024); this.length = 0; this.start = 0; }
  process(inputs, outputs) {
    // Keep the graph alive without playing the microphone back to the speakers.
    for (const output of outputs) for (const channel of output) channel.fill(0);
    const channels = inputs[0]; if (!channels?.length) return true;
    for (let i = 0; i < channels[0].length; i++) {
      if (!this.length) this.start = (currentFrame + i) / sampleRate;
      let value = 0; for (const channel of channels) value += channel[i] || 0;
      this.buffer[this.length++] = value / channels.length;
      if (this.length === this.buffer.length) {
        this.port.postMessage({ samples: this.buffer, time: this.start }, [this.buffer.buffer]);
        this.buffer = new Float32Array(1024); this.length = 0;
      }
    }
    return true;
  }
}
registerProcessor("ambient-audio-capture", AmbientAudioCapture);
