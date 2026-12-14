import React from "react";
import { AbsoluteFill, spring, useCurrentFrame, useVideoConfig } from "remotion";
import { C, FONT_MONO } from "../theme";
import { Arrow, SketchBox } from "../components/Sketch";
import { Ease, P } from "../lib/anim";

export const S0Title: React.FC = () => {
  const frame = useCurrentFrame();
  const { fps } = useVideoConfig();
  const pop = spring({
    frame,
    fps,
    config: { damping: 200, mass: 0.9, stiffness: 110 },
    durationInFrames: 30,
  });
  const eyebrow = Ease(frame, 8, 20);
  const under = P(frame, 30, 46);
  const sub = Ease(frame, 46, 24);
  const doodle = Ease(frame, 78, 20);
  const a1 = P(frame, 110, 34);
  const a2 = P(frame, 152, 34);
  const slip = Ease(frame, 150, 20);
  const slipBack = Ease(frame, 190, 20);
  const foot = Ease(frame, 150, 22);

  return (
    <AbsoluteFill>
      <div
        style={{
          position: "absolute",
          left: 0,
          right: 0,
          top: 226,
          textAlign: "center",
          opacity: eyebrow,
          fontFamily: FONT_MONO,
          fontSize: 24,
          letterSpacing: 6,
          color: C.inkSoft,
        }}
      >
        4 分 30 秒 · 面向工程师的协议速通
      </div>

      <div
        style={{
          position: "absolute",
          left: 0,
          right: 0,
          top: 296,
          textAlign: "center",
          opacity: pop,
          transform: `scale(${0.96 + 0.04 * pop})`,
        }}
      >
        <span style={{ fontSize: 152, fontWeight: 800, letterSpacing: 14, color: C.ink }}>
          模型调用工具
        </span>
      </div>

      <svg width={1920} height={260} style={{ position: "absolute", left: 0, top: 470 }}>
        <path
          d="M 540 40 Q 720 22 960 34 T 1380 30"
          fill="none"
          stroke={C.accent}
          strokeWidth={8}
          strokeLinecap="round"
          pathLength={1}
          strokeDasharray={1}
          strokeDashoffset={1 - under}
          opacity={under > 0 ? 1 : 0}
        />
      </svg>

      <div
        style={{
          position: "absolute",
          left: 0,
          right: 0,
          top: 548,
          textAlign: "center",
          opacity: sub,
          transform: `translateY(${(1 - sub) * 14}px)`,
          fontFamily: FONT_MONO,
          fontSize: 40,
          letterSpacing: 1.5,
          color: C.inkSoft,
        }}
      >
        Function Calling · 一次完整的协议往返
      </div>

      <div style={{ opacity: doodle }}>
        <SketchBox
          x={560}
          y={690}
          w={240}
          h={120}
          p={P(frame, 78, 26)}
          seed="title-model"
          fill={C.blueSoft}
          stroke={C.blue}
          inner={{
            display: "flex",
            flexDirection: "column",
            alignItems: "center",
            justifyContent: "center",
            gap: 6,
          }}
        >
          <div style={{ fontSize: 34, fontWeight: 700 }}>模型</div>
          <div style={{ fontFamily: FONT_MONO, fontSize: 18, color: C.inkSoft }}>只输出意图</div>
        </SketchBox>

        <SketchBox
          x={1120}
          y={690}
          w={240}
          h={120}
          p={P(frame, 86, 26)}
          seed="title-prog"
          fill={C.greenSoft}
          stroke={C.green}
          inner={{
            display: "flex",
            flexDirection: "column",
            alignItems: "center",
            justifyContent: "center",
            gap: 6,
          }}
        >
          <div style={{ fontSize: 34, fontWeight: 700 }}>程序</div>
          <div style={{ fontFamily: FONT_MONO, fontSize: 18, color: C.inkSoft }}>执行 + 状态机</div>
        </SketchBox>

        <Arrow x1={812} y1={728} x2={1108} y2={728} p={a1} seed="title-a1" color={C.blue} width={3} bend={4} />
        <Arrow x1={1108} y1={776} x2={812} y2={776} p={a2} seed="title-a2" color={C.green} width={3} bend={4} />

        <div
          style={{
            position: "absolute",
            left: 860,
            width: 200,
            top: 692,
            textAlign: "center",
            fontFamily: FONT_MONO,
            fontSize: 20,
            color: C.blue,
            opacity: slip,
          }}
        >
          调用意图
        </div>
        <div
          style={{
            position: "absolute",
            left: 860,
            width: 200,
            top: 786,
            textAlign: "center",
            fontFamily: FONT_MONO,
            fontSize: 20,
            color: C.green,
            opacity: slipBack,
          }}
        >
          工具结果
        </div>
      </div>

      <div
        style={{
          position: "absolute",
          left: 0,
          right: 0,
          top: 852,
          textAlign: "center",
          opacity: foot,
          fontSize: 30,
          letterSpacing: 6,
          color: C.inkSoft,
        }}
      >
        模型动嘴 · 程序动手
      </div>
    </AbsoluteFill>
  );
};
