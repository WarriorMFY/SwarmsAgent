import React from "react";
import { AbsoluteFill, useCurrentFrame } from "remotion";
import { C, FONT_MONO } from "../theme";
import { RoleTag, SketchBox } from "../components/Sketch";
import { Captions, SceneHeader } from "../components/Chrome";
import { Cap, Ease, P } from "../lib/anim";

const CAPS: Cap[] = [
  { from: 0, to: 140, text: "模型本身没有记忆——它是无状态的" },
  { from: 140, to: 300, text: "每一轮请求，程序都要把完整历史重新发过去" },
  { from: 300, to: 450, text: "system 设定放在最前：角色、语气，还有当前时间" },
  { from: 450, to: 640, text: "用户的每句话、模型的调用意图、工具结果、最终回复，逐条落历史" },
  { from: 640, to: 830, text: "漏写任何一条，多轮就会断片：刚说完 8 点，又追问几点" },
  { from: 830, to: 1000, text: "当前时间是模型换算『明天』『早上』这类相对时间的唯一锚点" },
  { from: 1000, to: 1120, text: "历史会越滚越长：上下文窗口是硬约束，要截断、摘要或重开" },
  { from: 1120, to: 1200, text: "重开会话 = 清空历史，只保留 system 设定" },
];

const ROWS: Array<{
  role: string;
  color: string;
  bg: string;
  text: string;
  mono?: boolean;
  at: number;
}> = [
  { role: "system", color: C.inkSoft, bg: "#e8e4da", text: "角色 · 语气 · 当前时间", at: 280 },
  { role: "user", color: C.blue, bg: C.blueSoft, text: "提醒我喝水", at: 460 },
  { role: "assistant", color: C.violet, bg: C.violetSoft, text: "tool_calls: 1 个调用 · id=call_1", mono: true, at: 560 },
  { role: "tool", color: C.green, bg: C.greenSoft, text: "结果：已创建 · tool_call_id=call_1", mono: true, at: 620 },
  { role: "assistant", color: C.violet, bg: C.violetSoft, text: "好嘞，每天 8 点提醒你喝水", at: 700 },
  { role: "user", color: C.blue, bg: C.blueSoft, text: "改到 9 点", at: 840 },
];

export const S4State: React.FC = () => {
  const frame = useCurrentFrame();
  const ruler = Ease(frame, 1010, 70);

  return (
    <AbsoluteFill>
      <SceneHeader no="04" title="无状态模型 · 有状态客户端" tag="每轮重放完整历史" />

      {/* 左侧：消息日志卡片流 */}
      {ROWS.map((r, i) => {
        const y = 186 + i * 102;
        const o = Ease(frame, r.at, 16);
        return (
          <SketchBox
            key={i}
            x={120}
            y={y}
            w={940}
            h={84}
            p={P(frame, r.at, 22)}
            seed={`s4-row-${i}`}
            fill={C.card}
            stroke={C.ink}
            inner={{
              display: "flex",
              alignItems: "center",
              gap: 18,
              padding: "0 20px",
            }}
          >
            <RoleTag role={r.role} color={r.color} bg={r.bg} />
            <span
              style={{
                fontFamily: r.mono ? FONT_MONO : undefined,
                fontSize: r.mono ? 23 : 26,
                color: C.ink,
                opacity: o,
              }}
            >
              {r.text}
            </span>
          </SketchBox>
        );
      })}

      <SketchBox
        x={120}
        y={808}
        w={940}
        h={72}
        p={P(frame, 640, 22)}
        seed="s4-warn"
        fill={C.redSoft}
        stroke={C.red}
        inner={{
          display: "flex",
          alignItems: "center",
          justifyContent: "center",
          fontSize: 25,
          fontWeight: 700,
          color: C.red,
        }}
      >
        漏写任意一条 → 多轮断片：刚说完 8 点，又追问几点
      </SketchBox>

      {/* 右侧：注解面板 */}
      <SketchBox
        x={1120}
        y={186}
        w={700}
        h={160}
        p={P(frame, 30, 24)}
        seed="s4-note-a"
        fill={C.card}
        stroke={C.ink}
        inner={{ padding: "16px 24px", display: "flex", flexDirection: "column", gap: 10 }}
      >
        <span style={{ fontSize: 32, fontWeight: 700 }}>模型无记忆</span>
        <span style={{ fontSize: 24, color: C.inkSoft }}>每轮请求都重放全部历史</span>
        <span style={{ fontSize: 26, fontWeight: 700, color: C.accent }}>→ 客户端才是状态机</span>
      </SketchBox>

      <SketchBox
        x={1120}
        y={366}
        w={700}
        h={150}
        p={P(frame, 840, 24)}
        seed="s4-note-b"
        fill={C.card}
        stroke={C.ink}
        inner={{ padding: "16px 24px", display: "flex", flexDirection: "column", gap: 9 }}
      >
        <span style={{ fontSize: 30, fontWeight: 700 }}>当前时间锚点</span>
        <span style={{ fontSize: 23, color: C.ink }}>
          <span style={{ fontFamily: FONT_MONO }}>system</span> 里注入当前时间
        </span>
        <span style={{ fontSize: 22, color: C.inkSoft }}>
          模型据此换算『明天』『早上』这类相对时间
        </span>
      </SketchBox>

      <SketchBox
        x={1120}
        y={536}
        w={700}
        h={190}
        p={P(frame, 1000, 24)}
        seed="s4-note-c"
        fill={C.card}
        stroke={C.ink}
        inner={{ padding: "16px 24px", display: "flex", flexDirection: "column", gap: 12 }}
      >
        <span style={{ fontSize: 30, fontWeight: 700 }}>上下文窗口（硬约束）</span>
        <div
          style={{
            width: 640,
            height: 26,
            border: `2px solid ${C.ink}`,
            borderRadius: 5,
            backgroundImage: `repeating-linear-gradient(90deg, transparent 0 31px, ${C.inkFaint} 31px 32px)`,
            overflow: "hidden",
            boxSizing: "border-box",
          }}
        >
          <div
            style={{
              height: "100%",
              width: `${(0.2 + 0.8 * ruler) * 100}%`,
              background: C.accentSoft,
              borderRight: `2px solid ${C.accent}`,
              boxSizing: "border-box",
            }}
          />
        </div>
        <span style={{ fontSize: 22, color: C.inkSoft }}>
          越滚越长 → 截断 / 摘要 / 重开
        </span>
      </SketchBox>

      <SketchBox
        x={1120}
        y={746}
        w={700}
        h={134}
        p={P(frame, 1120, 24)}
        seed="s4-note-d"
        fill={C.ink}
        stroke={C.ink}
        inner={{
          padding: "16px 24px",
          display: "flex",
          flexDirection: "column",
          gap: 8,
          color: C.paper,
        }}
      >
        <span style={{ fontSize: 30, fontWeight: 700 }}>重开会话</span>
        <span style={{ fontSize: 23 }}>
          清空历史，只保留 <span style={{ fontFamily: FONT_MONO }}>system</span> 设定
        </span>
      </SketchBox>

      <Captions caps={CAPS} />
    </AbsoluteFill>
  );
};
