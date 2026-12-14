import { Easing, interpolate } from "remotion";

export const clamp01 = (v: number) => Math.max(0, Math.min(1, v));

/** 线性进度（用于逐笔描线） */
export const P = (frame: number, start: number, dur: number) =>
  interpolate(frame, [start, start + dur], [0, 1], {
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
  });

/** easeOut 进度（用于浮入） */
export const Ease = (frame: number, start: number, dur: number) =>
  interpolate(frame, [start, start + dur], [0, 1], {
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
    easing: Easing.out(Easing.cubic),
  });

export const lerp = (a: number, b: number, t: number) => a + (b - a) * t;

export type Cap = { from: number; to: number; text: string };
