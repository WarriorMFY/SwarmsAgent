import React from "react";
import { AbsoluteFill, interpolate, useCurrentFrame } from "remotion";
import { C, FONT_CN, FONT_MONO } from "../theme";
import { Cap, P } from "../lib/anim";

export const PaperBG: React.FC = () => (
  <>
    <AbsoluteFill
      style={{
        backgroundColor: C.paper,
        backgroundImage: `radial-gradient(circle, ${C.grid} 1.3px, transparent 1.4px)`,
        backgroundSize: "38px 38px",
      }}
    />
    <AbsoluteFill
      style={{
        background:
          "radial-gradient(ellipse at center, transparent 58%, rgba(70, 55, 30, 0.08) 100%)",
      }}
    />
  </>
);

export const SceneHeader: React.FC<{ no: string; title: string; tag?: string }> = ({
  no,
  title,
  tag,
}) => {
  const frame = useCurrentFrame();
  const p = P(frame, 0, 24);
  return (
    <div
      style={{
        position: "absolute",
        left: 100,
        top: 52,
        display: "flex",
        alignItems: "center",
        gap: 18,
        opacity: p,
      }}
    >
      <div
        style={{
          fontFamily: FONT_MONO,
          fontSize: 26,
          fontWeight: 700,
          color: "#fff",
          background: C.accent,
          padding: "4px 12px",
          borderRadius: 6,
          lineHeight: 1.2,
        }}
      >
        {no}
      </div>
      <div style={{ position: "relative" }}>
        <div style={{ fontSize: 46, fontWeight: 700, letterSpacing: 1, lineHeight: 1.15 }}>
          {title}
        </div>
        <div
          style={{
            position: "absolute",
            left: 0,
            bottom: -7,
            height: 4,
            borderRadius: 2,
            background: C.accent,
            width: `${p * 100}%`,
          }}
        />
      </div>
      {tag ? (
        <div
          style={{
            fontFamily: FONT_MONO,
            fontSize: 22,
            color: C.inkFaint,
            marginLeft: 10,
            letterSpacing: 0.5,
          }}
        >
          {tag}
        </div>
      ) : null}
    </div>
  );
};

export const Captions: React.FC<{ caps: Cap[] }> = ({ caps }) => {
  const frame = useCurrentFrame();
  const cur = caps.find((c) => frame >= c.from && frame < c.to);
  if (!cur) return null;
  const a = interpolate(frame, [cur.from, cur.from + 8], [0, 1], {
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
  });
  const b = interpolate(frame, [cur.to - 8, cur.to], [1, 0], {
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
  });
  const o = Math.min(a, b);
  const y = interpolate(o, [0, 1], [10, 0]);
  return (
    <div
      style={{
        position: "absolute",
        left: 0,
        right: 0,
        bottom: 42,
        display: "flex",
        justifyContent: "center",
        opacity: o,
        transform: `translateY(${y}px)`,
        pointerEvents: "none",
      }}
    >
      <div
        style={{
          display: "flex",
          alignItems: "center",
          gap: 16,
          maxWidth: 1640,
          background: "rgba(31, 36, 48, 0.93)",
          color: "#f8f5ee",
          padding: "14px 30px",
          borderRadius: 10,
          boxShadow: "0 10px 26px rgba(40, 32, 16, 0.18)",
          fontFamily: FONT_CN,
          fontSize: 30,
          fontWeight: 500,
          lineHeight: 1.35,
          letterSpacing: 0.3,
        }}
      >
        <span
          style={{
            width: 6,
            alignSelf: "stretch",
            minHeight: 26,
            borderRadius: 3,
            background: C.accent,
            flex: "0 0 auto",
          }}
        />
        <span>{cur.text}</span>
      </div>
    </div>
  );
};

export const GlobalChrome: React.FC<{ frame: number; duration: number }> = ({
  frame,
  duration,
}) => {
  const p = Math.max(0, Math.min(1, frame / Math.max(1, duration - 1)));
  return (
    <>
      <div
        style={{
          position: "absolute",
          left: 0,
          top: 0,
          height: 6,
          width: `${p * 100}%`,
          background: C.accent,
          zIndex: 50,
        }}
      />
      <div
        style={{
          position: "absolute",
          right: 100,
          top: 62,
          fontFamily: FONT_MONO,
          fontSize: 21,
          letterSpacing: 2,
          color: C.inkFaint,
          zIndex: 50,
        }}
      >
        FUNCTION CALLING · 速通
      </div>
    </>
  );
};
