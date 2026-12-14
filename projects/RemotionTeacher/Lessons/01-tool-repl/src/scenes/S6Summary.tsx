import React from "react";
import { AbsoluteFill, useCurrentFrame } from "remotion";
import { C, FONT_MONO } from "../theme";
import { Arrow, SketchBox } from "../components/Sketch";
import { SceneHeader } from "../components/Chrome";
import { Ease, P } from "../lib/anim";

const STEPS = [
  "契约定边界",
  "模型只提议",
  "程序来执行",
  "按编号回传",
  "再问一次成正文",
];

export const S6Summary: React.FC = () => {
  const frame = useCurrentFrame();
  const banner = P(frame, 170, 24);
  const foot = Ease(frame, 220, 20);

  return (
    <AbsoluteFill>
      <SceneHeader no="06" title="小结口诀" tag="带走的五句话" />

      {STEPS.map((s, i) => {
        const x = 90 + i * 360;
        const at = 10 + i * 30;
        return (
          <React.Fragment key={s}>
            <SketchBox
              x={x}
              y={340}
              w={300}
              h={132}
              p={P(frame, at, 22)}
              seed={`s6-step-${i}`}
              fill={i === 0 ? C.accentSoft : C.card}
              stroke={i === 0 ? C.accent : C.ink}
              inner={{
                display: "flex",
                flexDirection: "column",
                alignItems: "center",
                justifyContent: "center",
                gap: 6,
              }}
            >
              <span
                style={{
                  fontFamily: FONT_MONO,
                  fontSize: 20,
                  fontWeight: 700,
                  color: C.accent,
                }}
              >
                0{i + 1}
              </span>
              <span style={{ fontSize: 28, fontWeight: 700 }}>{s}</span>
            </SketchBox>
            {i < STEPS.length - 1 ? (
              <Arrow
                x1={x + 306}
                y1={406}
                x2={x + 354}
                y2={406}
                p={P(frame, at + 22, 16)}
                seed={`s6-arrow-${i}`}
                bend={2}
                color={C.inkSoft}
                width={3}
              />
            ) : null}
          </React.Fragment>
        );
      })}

      <SketchBox
        x={210}
        y={560}
        w={1500}
        h={130}
        p={banner}
        seed="s6-banner"
        fill={C.ink}
        stroke={C.ink}
        inner={{
          display: "flex",
          alignItems: "center",
          justifyContent: "center",
          color: C.paper,
          fontSize: 46,
          fontWeight: 700,
          letterSpacing: 3,
        }}
      >
        模型无状态 · 客户端是状态机
      </SketchBox>

      <div
        style={{
          position: "absolute",
          left: 0,
          right: 0,
          top: 770,
          textAlign: "center",
          opacity: foot,
          fontFamily: FONT_MONO,
          fontSize: 24,
          letterSpacing: 2,
          color: C.inkFaint,
        }}
      >
        FUNCTION CALLING 速通 · 完
      </div>
    </AbsoluteFill>
  );
};
