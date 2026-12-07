/**
 * Procedural Web Audio Foley & earcon synthesizer for tactile drawing, 3D assembly,
 * Aqua gel pills, Polaroid placement, sparkle dissolve, pinned-card tuck/unpin,
 * fullscreen slide, copy-tick, page-clear, and agent earcons.
 */

export type FoleySoundKind =
  | 'pen_scratch'
  | 'pen_flick'
  | 'target_ping'
  | 'card_pop'
  | 'paper_place'
  | 'photo_drop'
  | 'gel_pop'
  | 'badge_pop'
  | 'build_3d'
  | 'sparkle'
  | 'whoosh'
  | 'paper_rustle'
  | 'task_done'
  | 'barge_in'
  | 'text_open'
  | 'text_close'
  | 'text_send'
  | 'part_pop'
  | 'slide'
  | 'pin_tuck'
  | 'pin_unpin'
  | 'copy_tick'
  | 'page_clear'
  | 'agent_launch'
  | 'agent_done'
  | 'agent_needs_you'
  | 'question_chime';

const RAPID_COOLDOWN_KINDS = new Set<FoleySoundKind>(['part_pop', 'pen_scratch', 'pen_flick']);

class FoleyAudioEngine {
  private ctx: AudioContext | null = null;
  private masterOut: AudioNode | null = null;
  private muted = false;
  private lastPlayedMs = new Map<FoleySoundKind, number>();

  public setMuted(muted: boolean): void {
    this.muted = muted;
  }

  public isMuted(): boolean {
    return this.muted;
  }

  private ensureContext(): AudioContext | null {
    if (this.muted || typeof window === 'undefined') return null;
    const AudioCtx = window.AudioContext || (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
    if (!AudioCtx) return null;
    if (!this.ctx) {
      try {
        this.ctx = new AudioCtx();
        if (typeof this.ctx.createDynamicsCompressor === 'function') {
          const comp = this.ctx.createDynamicsCompressor();
          comp.threshold.setValueAtTime(-16, this.ctx.currentTime);
          comp.knee.setValueAtTime(18, this.ctx.currentTime);
          comp.ratio.setValueAtTime(4, this.ctx.currentTime);
          comp.attack.setValueAtTime(0.004, this.ctx.currentTime);
          comp.release.setValueAtTime(0.12, this.ctx.currentTime);
          comp.connect(this.ctx.destination);
          this.masterOut = comp;
        } else {
          this.masterOut = this.ctx.destination;
        }
      } catch {
        return null;
      }
    }
    if (this.ctx.state === 'suspended') {
      void this.ctx.resume().catch(() => {});
    }
    return this.ctx;
  }

  private outputNode(ctx: AudioContext): AudioNode {
    return this.masterOut || ctx.destination;
  }

  public play(kind: FoleySoundKind): void {
    const nowMs = typeof performance !== 'undefined' ? performance.now() : Date.now();
    if (RAPID_COOLDOWN_KINDS.has(kind)) {
      const prev = this.lastPlayedMs.get(kind) ?? -Infinity;
      if (nowMs - prev < 45) return;
    }
    this.lastPlayedMs.set(kind, nowMs);

    const ctx = this.ensureContext();
    if (!ctx) return;
    try {
      const now = ctx.currentTime;
      switch (kind) {
        case 'pen_scratch':
          this.playFilteredNoise(ctx, now, 0.055, 1900, 0.024);
          break;
        case 'pen_flick':
          this.playFilteredNoise(ctx, now, 0.045, 4200, 0.022);
          break;
        case 'paper_rustle':
          this.playFilteredNoise(ctx, now, 0.11, 1150, 0.036);
          break;
        case 'card_pop':
        case 'paper_place':
          this.playFilteredNoise(ctx, now, 0.11, 2100, 0.024);
          this.playTone(ctx, now, 260, 150, 0.065, 0.028, 'triangle');
          break;
        case 'photo_drop':
          this.playTone(ctx, now, 320, 180, 0.075, 0.028, 'sine');
          this.playFilteredNoise(ctx, now + 0.02, 0.085, 3600, 0.02);
          break;
        case 'gel_pop':
          this.playTone(ctx, now, 430, 760, 0.055, 0.028, 'sine');
          this.playTone(ctx, now + 0.035, 760, 520, 0.045, 0.018, 'sine');
          break;
        case 'badge_pop':
          this.playTone(ctx, now, 760, 1180, 0.055, 0.024, 'sine');
          break;
        case 'build_3d':
          this.playTone(ctx, now, 520, 960, 0.075, 0.02, 'triangle');
          this.playTone(ctx, now + 0.04, 1320, 1100, 0.085, 0.015, 'sine');
          break;
        case 'part_pop':
          this.playFilteredNoise(ctx, now, 0.024, 2800, 0.016);
          this.playTone(ctx, now, 640, 420, 0.042, 0.022, 'triangle');
          break;
        case 'slide':
          this.playSweepNoise(ctx, now, 0.14, 900, 1600, 0.022);
          this.playTone(ctx, now, 280, 440, 0.12, 0.016, 'sine');
          break;
        case 'pin_tuck':
          this.playTone(ctx, now, 380, 680, 0.06, 0.026, 'sine');
          this.playFilteredNoise(ctx, now + 0.018, 0.03, 3200, 0.016);
          break;
        case 'pin_unpin':
          this.playTone(ctx, now, 680, 360, 0.065, 0.024, 'sine');
          this.playFilteredNoise(ctx, now + 0.01, 0.045, 1800, 0.012);
          break;
        case 'copy_tick':
          this.playTone(ctx, now, 1400, 1400, 0.025, 0.024, 'sine');
          this.playTone(ctx, now + 0.03, 2100, 2100, 0.025, 0.022, 'sine');
          break;
        case 'page_clear':
          this.playSweepNoise(ctx, now, 0.19, 1400, 420, 0.026);
          this.playTone(ctx, now + 0.02, 587.33, 392.0, 0.14, 0.02, 'sine');
          break;
        case 'agent_launch':
          this.playTone(ctx, now, 440, 440, 0.065, 0.024, 'triangle');
          this.playTone(ctx, now + 0.055, 659.25, 659.25, 0.09, 0.026, 'sine');
          break;
        case 'agent_done':
          this.playTone(ctx, now, 523.25, 523.25, 0.08, 0.024, 'sine');
          this.playTone(ctx, now + 0.06, 659.25, 659.25, 0.08, 0.024, 'sine');
          this.playTone(ctx, now + 0.12, 783.99, 783.99, 0.14, 0.028, 'sine');
          break;
        case 'agent_needs_you':
          this.playTone(ctx, now, 587.33, 587.33, 0.08, 0.024, 'triangle');
          this.playTone(ctx, now + 0.09, 783.99, 783.99, 0.12, 0.024, 'sine');
          break;
        case 'question_chime':
          this.playTone(ctx, now, 523.25, 587.33, 0.075, 0.022, 'sine');
          this.playTone(ctx, now + 0.07, 783.99, 880.0, 0.11, 0.024, 'sine');
          break;
        case 'sparkle':
          this.playTone(ctx, now, 1760, 1760, 0.11, 0.016, 'sine');
          this.playTone(ctx, now + 0.04, 2349, 2349, 0.12, 0.015, 'sine');
          this.playTone(ctx, now + 0.08, 3136, 3136, 0.14, 0.013, 'sine');
          break;
        case 'whoosh':
          this.playFilteredNoise(ctx, now, 0.18, 580, 0.03);
          this.playTone(ctx, now, 290, 160, 0.14, 0.02, 'sine');
          break;
        case 'target_ping':
          this.playTone(ctx, now, 740, 1080, 0.12, 0.038, 'sine');
          break;
        case 'barge_in':
          this.playTone(ctx, now, 480, 260, 0.06, 0.028, 'sine');
          break;
        case 'task_done':
          this.playTone(ctx, now, 523.25, 523.25, 0.09, 0.034, 'sine');
          this.playTone(ctx, now + 0.08, 659.25, 783.99, 0.16, 0.038, 'sine');
          break;
        case 'text_open':
          this.playTone(ctx, now, 160, 280, 0.085, 0.026, 'sine');
          break;
        case 'text_close':
          this.playTone(ctx, now, 320, 170, 0.085, 0.024, 'sine');
          break;
        case 'text_send':
          this.playTone(ctx, now, 360, 580, 0.065, 0.026, 'sine');
          break;
      }
    } catch {
      // Ignore audio scheduling errors in restricted contexts
    }
  }

  private playTone(
    ctx: AudioContext,
    start: number,
    f0: number,
    f1: number,
    dur: number,
    gainPeak: number,
    type: OscillatorType,
  ): void {
    const osc = ctx.createOscillator();
    const gain = ctx.createGain();
    osc.type = type;
    osc.frequency.setValueAtTime(f0, start);
    osc.frequency.exponentialRampToValueAtTime(Math.max(40, f1), start + dur);
    gain.gain.setValueAtTime(0.0001, start);
    gain.gain.linearRampToValueAtTime(gainPeak, start + 0.012);
    gain.gain.exponentialRampToValueAtTime(0.0001, start + dur);
    osc.connect(gain);
    gain.connect(this.outputNode(ctx));
    osc.start(start);
    osc.stop(start + dur + 0.01);
  }

  private playFilteredNoise(
    ctx: AudioContext,
    start: number,
    dur: number,
    centerHz: number,
    gainPeak: number,
  ): void {
    this.playSweepNoise(ctx, start, dur, centerHz, centerHz, gainPeak);
  }

  private playSweepNoise(
    ctx: AudioContext,
    start: number,
    dur: number,
    hz0: number,
    hz1: number,
    gainPeak: number,
  ): void {
    const sampleCount = Math.max(1, Math.floor(ctx.sampleRate * dur));
    const buffer = ctx.createBuffer(1, sampleCount, ctx.sampleRate);
    const ch = buffer.getChannelData(0);
    for (let i = 0; i < sampleCount; i++) {
      ch[i] = (Math.random() * 2 - 1) * Math.sin((Math.PI * i) / sampleCount);
    }
    const src = ctx.createBufferSource();
    src.buffer = buffer;
    const filter = ctx.createBiquadFilter();
    filter.type = 'bandpass';
    filter.frequency.setValueAtTime(hz0, start);
    if (hz1 !== hz0) {
      filter.frequency.exponentialRampToValueAtTime(Math.max(60, hz1), start + dur);
    }
    filter.Q.setValueAtTime(1.8, start);
    const gain = ctx.createGain();
    gain.gain.setValueAtTime(gainPeak, start);
    gain.gain.exponentialRampToValueAtTime(0.0001, start + dur);
    src.connect(filter);
    filter.connect(gain);
    gain.connect(this.outputNode(ctx));
    src.start(start);
  }
}

export const foleyAudio = new FoleyAudioEngine();
