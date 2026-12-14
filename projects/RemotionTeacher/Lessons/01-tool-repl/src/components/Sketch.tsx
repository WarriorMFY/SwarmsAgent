import React from "react";
import { C, FONT_CN, FONT_MONO } from "../theme";
import { clamp01 } from "../lib/anim";
import { arrowHeadPath, roughCurve, roughRectPath } from "../lib/rough";

export const SketchBox: React.FC<{
  x: number;
  y: number;
  w: number;
  h: number;
  p?: number;
  seed?: string | number;
  fill?: string;
  fillOpacity?: number;
  stroke?: string;
  strokeWidth?: number;
  opacity?: number;
  inner?: React.CSSProperties;
  children?: React.ReactNode;
}> = ({
  x,
  y,
  w,
  h,
  p = 1,
  seed = "box",
  fill,
  fillOpacity = 1,
  stroke = C.ink,
  strokeWidth = 2.6,
  opacity = 1,
  inner,
  children,
}) => {
  const pp = clamp01(p);
  if (pp <= 0.001) return null;
  const d = roughRectPath(w, h, seed);
  const childOpacity = clamp01((pp - 0.45) / 0.55);
  return (
    <div style={{ position: "absolute", left: x, top: y, width: w, height: h, opacity }}>
      <svg
        width={w}
        height={h}
        viewBox={`0 0 ${w} ${h}`}
        style={{ position: "absolute", left: 0, top: 0, overflow: "visible" }}
      >
        {fill ? <path d={d} fill={fill} fillOpacity={fillOpacity} /> : null}
        <path
          d={d}
          fill="none"
          stroke={stroke}
          strokeWidth={strokeWidth}
          strokeLinecap="round"
          strokeLinejoin="round"
          pathLength={1}
          strokeDasharray={1}
          strokeDashoffset={1 - pp}
        />
      </svg>
      <div
        style={{
          position: "relative",
          width: "100%",
          height: "100%",
          boxSizing: "border-box",
          opacity: childOpacity,
          ...inner,
        }}
      >
        {children}
      </div>
    </div>
  );
};

export const Arrow: React.FC<{
  x1: number;
  y1: number;
  x2: number;
  y2: number;
  p: number;
  color?: string;
  width?: number;
  seed?: string | number;
  bend?: number;
  head?: boolean;
  opacity?: number;
}> = ({
  x1,
  y1,
  x2,
  y2,
  p,
  color = C.inkSoft,
  width = 3,
  seed = "arrow",
  bend = 5,
  head = true,
  opacity = 1,
}) => {
  const pp = clamp01(p);
  if (pp <= 0.001) return null;
  const { d } = roughCurve(x1, y1, x2, y2, seed, bend);
  const hd = arrowHeadPath(x1, y1, x2, y2, 15);
  return (
    <svg
      width={1920}
      height={1080}
      style={{
        position: "absolute",
        left: 0,
        top: 0,
        overflow: "visible",
        opacity,
        pointerEvents: "none",
      }}
    >
      <path
        d={d}
        fill="none"
        stroke={color}
        strokeWidth={width}
        strokeLinecap="round"
        pathLength={1}
        strokeDasharray={1}
        strokeDashoffset={1 - pp}
      />
      {head ? (
        <path
          d={hd}
          fill="none"
          stroke={color}
          strokeWidth={width}
          strokeLinecap="round"
          strokeLinejoin="round"
          opacity={clamp01((pp - 0.8) / 0.2)}
        />
      ) : null}
    </svg>
  );
};

export const Tag: React.FC<{
  text: string;
  color?: string;
  bg?: string;
  size?: number;
  mono?: boolean;
  style?: React.CSSProperties;
}> = ({ text, color = C.ink, bg = "#e8e4da", size = 20, mono = false, style }) => (
  <span
    style={{
      display: "inline-flex",
      alignItems: "center",
      padding: `${Math.round(size * 0.18)}px ${Math.round(size * 0.5)}px`,
      borderRadius: 6,
      background: bg,
      color,
      fontFamily: mono ? FONT_MONO : FONT_CN,
      fontSize: size,
      fontWeight: 700,
      lineHeight: 1.1,
      whiteSpace: "nowrap",
      ...style,
    }}
  >
    {text}
  </span>
);

/** 角色标签（system / user / assistant / tool） */
export const RoleTag: React.FC<{ role: string; color: string; bg: string }> = ({
  role,
  color,
  bg,
}) => (
  <span
    style={{
      display: "inline-flex",
      alignItems: "center",
      justifyContent: "center",
      width: 150,
      padding: "6px 0",
      borderRadius: 6,
      background: bg,
      color,
      fontFamily: FONT_MONO,
      fontSize: 22,
      fontWeight: 700,
      flex: "0 0 auto",
    }}
  >
    {role}
  </span>
);

export const Mono: React.FC<{ children: React.ReactNode; color?: string; size?: number }> = ({
  children,
  color,
  size,
}) => (
  <span
    style={{
      fontFamily: FONT_MONO,
      color,
      fontSize: size,
    }}
  >
    {children}
  </span>
);
