import React from "react";
import { AbsoluteFill, useCurrentFrame } from "remotion";
import { C, FONT_MONO } from "../theme";
import { Arrow, SketchBox } from "../components/Sketch";
import { Captions, SceneHeader } from "../components/Chrome";
import { Cap, Ease, P } from "../lib/anim";

const CAPS: Cap[] = [
  { from: 0, to: 140, text: "先给你一个类比：Function Calling，本质上是一次 RPC 调用" },
  { from: 140, to: 300, text: "模型像只会『发请求』的客户端——它返回调用意图，不负责执行" },
  { from: 300, to: 460, text: "工具说明书，对应你熟悉的『接口文档 + 参数 Schema』" },
  { from: 460, to: 620, text: "它不会记住上一轮：对话历史由客户端维护，客户端才是状态机" },
  { from: 620, to: 790, text: "模型给的参数只是文本，程序和 Schema 负责校验" },
  { from: 790, to: 1000, text: "所以职责划分很清晰：模型做决策，程序做执行与兜底" },
  { from: 1000, to: 1180, text: "但别忘了和普通 RPC 最大的不同——模型是非确定性的" },
  { from: 1180, to: 1350, text: "同输入 ≠ 同输出，所以工程上要：校验、容错、评测" },
];

const ROWS = [
  { left: "RPC 调用", right: "模型只返回调用意图（不执行）" },
  { left: "接口文档", right: "工具 description + parameters" },
  { left: "状态机", right: "客户端维护对话历史" },
  { left: "Schema 校验", right: "程序校验模型给的参数" },
];

const T = [100, 310, 520, 730];

export const S1MentalModel: React.FC = () => {
  const frame = useCurrentFrame();
  const banner = P(frame, 1000, 26);
  const cell: React.CSSProperties = {
    height: "100%",
    display: "flex",
    alignItems: "center",
    paddingLeft: 32,
    paddingRight: 18,
    fontSize: 32,
    fontWeight: 600,
  };

  return (
    <AbsoluteFill>
      <SceneHeader no="01" title="心智模型" tag="它像什么 · 不像什么" />

      <div
        style={{
          position: "absolute",
          left: 132,
          top: 172,
          display: "flex",
          alignItems: "center",
          gap: 12,
          opacity: Ease(frame, 20, 18),
        }}
      >
        <span style={{ width: 14, height: 14, background: C.inkSoft, borderRadius: 3 }} />
        <span style={{ fontSize: 26, fontWeight: 700, color: C.inkSoft, letterSpacing: 1 }}>
          你已经熟悉的
        </span>
      </div>
      <div
        style={{
          position: "absolute",
          left: 1170,
          top: 172,
          display: "flex",
          alignItems: "center",
          gap: 12,
          opacity: Ease(frame, 40, 18),
        }}
      >
        <span style={{ width: 14, height: 14, background: C.accent, borderRadius: 3 }} />
        <span style={{ fontSize: 26, fontWeight: 700, color: C.accent, letterSpacing: 1 }}>
          Function Calling 里对应的
        </span>
      </div>

      {ROWS.map((r, i) => {
        const y = 240 + i * 140;
        const t = T[i];
        return (
          <React.Fragment key={i}>
            <SketchBox
              x={130}
              y={y}
              w={620}
              h={102}
              p={P(frame, t, 26)}
              seed={`s1-l-${i}`}
              fill={C.card}
              inner={cell}
            >
              {r.left}
            </SketchBox>
            <Arrow
              x1={770}
              y1={y + 51}
              x2={1156}
              y2={y + 51}
              p={P(frame, t + 40, 24)}
              seed={`s1-a-${i}`}
              bend={4}
              color={C.inkSoft}
            />
            <SketchBox
              x={1170}
              y={y}
              w={620}
              h={102}
              p={P(frame, t + 22, 26)}
              seed={`s1-r-${i}`}
              fill={C.accentSoft}
              stroke={C.accent}
              inner={cell}
            >
              {r.right}
            </SketchBox>
          </React.Fragment>
        );
      })}

      <SketchBox
        x={130}
        y={840}
        w={1660}
        h={84}
        p={banner}
        seed="s1-banner"
        fill={C.ink}
        stroke={C.ink}
        inner={{
          display: "flex",
          alignItems: "center",
          justifyContent: "center",
          gap: 14,
          color: C.paper,
          fontSize: 29,
          fontWeight: 600,
        }}
      >
        <span>
          模型是<span style={{ color: "#f6b352" }}>非确定性</span>的：同输入 ≠ 同输出
        </span>
        <span style={{ color: "#f6b352" }}>→</span>
        <span style={{ fontFamily: FONT_MONO }}>要校验 · 要容错 · 要评测</span>
      </SketchBox>

      <Captions caps={CAPS} />
    </AbsoluteFill>
  );
};
