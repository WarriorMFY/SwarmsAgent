import React from "react";
import { AbsoluteFill, useCurrentFrame } from "remotion";
import { C, FONT_MONO } from "../theme";
import { Arrow, SketchBox, Tag } from "../components/Sketch";
import { Captions, SceneHeader } from "../components/Chrome";
import { Cap, Ease, P } from "../lib/anim";

const PX = 380; // 程序生命线
const MX = 830; // 模型生命线

const CAPS: Cap[] = [
  { from: 0, to: 140, text: "把一次工具调用画成协议时序图：两个参与者——程序、模型" },
  { from: 140, to: 300, text: "第一趟：程序把对话历史连同工具说明书一起发给模型" },
  { from: 300, to: 470, text: "模型有两种回复：要么直接给文本，要么返回『工具调用意图』" },
  { from: 470, to: 650, text: "调用意图包含三样：工具名、参数文本、调用编号" },
  { from: 650, to: 850, text: "程序收到后：解析参数 → 校验边界 → 执行工具 → 组装结果" },
  { from: 850, to: 1010, text: "模型给的参数只是文本，校验这一步不能省" },
  { from: 1010, to: 1200, text: "第四步：把工具结果连同对应的调用编号，再发回给模型" },
  { from: 1200, to: 1400, text: "关键点：至少两次往返——第二次模型才把结果组织成用户答复" },
  { from: 1400, to: 1560, text: "跳过第二次往返，用户只能看到『调用意图』，看不到答复" },
  { from: 1560, to: 1720, text: "一次可以返回多个调用意图：并行执行，按编号一一回传" },
  { from: 1720, to: 1900, text: "tool_choice 决定调不调由谁拍板：auto / required / none" },
  { from: 1900, to: 2030, text: "串起来：每天早上 8 点提醒我喝水 → 意图 → 创建 → 回传 → 确认" },
  { from: 2030, to: 2100, text: "调不调、调哪个、参数怎么填，是模型基于契约与历史的决策" },
];

const ROLES = [
  { role: "system", desc: "角色 · 语气 · 当前时间", color: C.inkSoft, bg: "#e8e4da", at: 60 },
  { role: "user", desc: "用户输入", color: C.blue, bg: C.blueSoft, at: 120 },
  { role: "assistant", desc: "文本回复，或工具调用意图 tool_calls", color: C.violet, bg: C.violetSoft, at: 180 },
  { role: "tool", desc: "工具结果，带 tool_call_id", color: C.green, bg: C.greenSoft, at: 240 },
];

const SELF_STEPS = ["解析参数", "校验边界", "执行工具", "组装结果"];

export const S3Sequence: React.FC = () => {
  const frame = useCurrentFrame();

  const a1 = P(frame, 80, 55);
  const a2 = P(frame, 300, 55);
  const selfBox = P(frame, 650, 28);
  const a4 = P(frame, 1010, 55);
  const a5 = P(frame, 1250, 55);

  const rolePan = P(frame, 40, 26);
  const panA = P(frame, 1200, 24);
  const panB = P(frame, 1560, 22);
  const panC = P(frame, 1720, 22);
  const panD = P(frame, 1900, 22);

  return (
    <AbsoluteFill>
      <SceneHeader no="03" title="一次调用的协议时序" tag="★ 全片重点" />

      {/* 生命线 */}
      <svg
        width={1920}
        height={1080}
        style={{ position: "absolute", left: 0, top: 0, pointerEvents: "none" }}
      >
        <path
          d={`M ${PX} 218 L ${PX} 900`}
          stroke={C.inkFaint}
          strokeWidth={2.5}
          strokeDasharray="9 11"
          opacity={Ease(frame, 20, 20)}
        />
        <path
          d={`M ${MX} 218 L ${MX} 900`}
          stroke={C.inkFaint}
          strokeWidth={2.5}
          strokeDasharray="9 11"
          opacity={Ease(frame, 26, 20)}
        />
      </svg>

      {/* 参与者 */}
      <SketchBox
        x={250}
        y={152}
        w={260}
        h={64}
        p={P(frame, 10, 24)}
        seed="s3-prog"
        fill={C.greenSoft}
        stroke={C.green}
        inner={{
          display: "flex",
          alignItems: "center",
          justifyContent: "center",
          fontSize: 32,
          fontWeight: 700,
          color: C.ink,
        }}
      >
        程序
      </SketchBox>
      <SketchBox
        x={700}
        y={152}
        w={260}
        h={64}
        p={P(frame, 16, 24)}
        seed="s3-model"
        fill={C.blueSoft}
        stroke={C.blue}
        inner={{
          display: "flex",
          alignItems: "center",
          justifyContent: "center",
          fontSize: 32,
          fontWeight: 700,
          color: C.ink,
        }}
      >
        模型
      </SketchBox>

      {/* ① */}
      <Arrow x1={390} y1={316} x2={820} y2={316} p={a1} seed="s3-a1" color={C.blue} width={3.2} bend={4} />
      <div
        style={{
          position: "absolute",
          left: 400,
          top: 268,
          width: 420,
          textAlign: "center",
          fontSize: 24,
          fontWeight: 600,
          opacity: Ease(frame, 90, 16),
        }}
      >
        ① 请求：<span style={{ fontFamily: FONT_MONO, fontSize: 22 }}>messages + tools</span>
      </div>

      {/* ② */}
      <Arrow x1={822} y1={462} x2={390} y2={462} p={a2} seed="s3-a2" color={C.blue} width={3.2} bend={4} />
      <div
        style={{
          position: "absolute",
          left: 400,
          top: 372,
          width: 420,
          textAlign: "center",
          opacity: Ease(frame, 316, 18),
        }}
      >
        <div style={{ fontSize: 25, fontWeight: 700 }}>② 工具调用意图</div>
        <div style={{ fontFamily: FONT_MONO, fontSize: 20, color: C.inkSoft, marginTop: 4 }}>
          工具名 · 参数文本 · 调用编号
        </div>
      </div>
      <div
        style={{
          position: "absolute",
          left: 400,
          top: 474,
          width: 420,
          textAlign: "center",
          fontSize: 20,
          color: C.inkSoft,
          opacity: Ease(frame, 430, 18),
        }}
      >
        或：直接返回纯文本（不需要工具）
      </div>

      {/* ③ 程序内部自环 */}
      <SketchBox
        x={130}
        y={538}
        w={500}
        h={112}
        p={selfBox}
        seed="s3-self"
        fill={C.card}
        stroke={C.ink}
        inner={{ padding: "6px 16px", display: "flex", flexDirection: "column", gap: 6 }}
      >
        <div style={{ fontSize: 20, fontWeight: 700, color: C.inkSoft }}>③ 程序内部</div>
        <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 8 }}>
          {SELF_STEPS.map((s, i) => {
            const o = Ease(frame, 700 + i * 50, 14);
            return (
              <div
                key={s}
                style={{
                  textAlign: "center",
                  fontSize: 21,
                  fontWeight: 600,
                  padding: "5px 0",
                  borderRadius: 6,
                  border: `1.5px solid ${C.inkFaint}`,
                  background: C.paper,
                  opacity: o,
                  transform: `translateY(${(1 - o) * 6}px)`,
                }}
              >
                {s}
              </div>
            );
          })}
        </div>
      </SketchBox>

      {/* ④ */}
      <Arrow x1={390} y1={760} x2={820} y2={760} p={a4} seed="s3-a4" color={C.accent} width={3.4} bend={4} />
      <div
        style={{
          position: "absolute",
          left: 400,
          top: 672,
          width: 420,
          textAlign: "center",
          opacity: Ease(frame, 1026, 18),
        }}
      >
        <div style={{ fontSize: 24, fontWeight: 700 }}>
          ④ 工具结果 +{" "}
          <span style={{ fontFamily: FONT_MONO, color: C.accent, fontSize: 22 }}>tool_call_id</span>
        </div>
        <div style={{ fontFamily: FONT_MONO, fontSize: 19, color: C.inkSoft, marginTop: 4 }}>
          按调用编号一一对应
        </div>
      </div>

      {/* ⑤ */}
      <Arrow x1={822} y1={860} x2={390} y2={860} p={a5} seed="s3-a5" color={C.ink} width={3.2} bend={4} />
      <div
        style={{
          position: "absolute",
          left: 400,
          top: 804,
          width: 420,
          textAlign: "center",
          fontSize: 24,
          fontWeight: 700,
          opacity: Ease(frame, 1266, 18),
        }}
      >
        ⑤ 最终回复（用户可读）
      </div>

      {/* 右侧：消息角色 */}
      <SketchBox
        x={1060}
        y={150}
        w={760}
        h={252}
        p={rolePan}
        seed="s3-roles"
        fill={C.card}
        stroke={C.ink}
        inner={{ padding: "12px 22px", display: "flex", flexDirection: "column", gap: 8 }}
      >
        <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
          <span style={{ fontFamily: FONT_MONO, fontSize: 20, fontWeight: 700, color: C.accent }}>
            messages
          </span>
          <span style={{ fontSize: 23, fontWeight: 700 }}>消息角色</span>
        </div>
        {ROLES.map((r) => {
          const o = Ease(frame, r.at, 14);
          return (
            <div
              key={r.role}
              style={{
                display: "flex",
                alignItems: "center",
                gap: 12,
                opacity: o,
                transform: `translateX(${(1 - o) * 8}px)`,
              }}
            >
              <Tag text={r.role} mono size={18} bg={r.bg} color={r.color} />
              <span style={{ fontSize: 22, color: C.ink }}>{r.desc}</span>
            </div>
          );
        })}
      </SketchBox>

      {/* 右侧：≥2 次往返 */}
      <SketchBox
        x={1060}
        y={416}
        w={760}
        h={102}
        p={panA}
        seed="s3-pan-a"
        fill={C.accentSoft}
        stroke={C.accent}
        inner={{ padding: "10px 22px", display: "flex", flexDirection: "column", gap: 6 }}
      >
        <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
          <span style={{ fontSize: 29, fontWeight: 700 }}>≥ 2 次模型往返</span>
          <Tag text="关键点" size={18} bg={C.accent} color="#fff" />
        </div>
        <div style={{ fontSize: 21, color: C.ink }}>
          第一次只说要调什么 · 第二次看到结果才组织答复
        </div>
      </SketchBox>

      {/* 右侧：可并发 */}
      <SketchBox
        x={1060}
        y={532}
        w={760}
        h={96}
        p={panB}
        seed="s3-pan-b"
        fill={C.card}
        stroke={C.ink}
        inner={{ padding: "10px 22px", display: "flex", flexDirection: "column", gap: 5 }}
      >
        <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
          <span style={{ fontSize: 26, fontWeight: 700, color: C.blue }}>可并发</span>
          <span style={{ fontSize: 21 }}>一次多个调用意图</span>
        </div>
        <div style={{ fontSize: 21, color: C.inkSoft }}>并行执行 → 按调用编号一一回传</div>
      </SketchBox>

      {/* 右侧：tool_choice */}
      <SketchBox
        x={1060}
        y={642}
        w={760}
        h={106}
        p={panC}
        seed="s3-pan-c"
        fill={C.card}
        stroke={C.ink}
        inner={{ padding: "10px 22px", display: "flex", flexDirection: "column", gap: 8 }}
      >
        <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
          <span style={{ fontFamily: FONT_MONO, fontSize: 23, fontWeight: 700, color: C.accent }}>
            tool_choice
          </span>
          <span style={{ fontSize: 21 }}>决定调不调由谁拍板</span>
        </div>
        <div style={{ display: "flex", alignItems: "center", gap: 14, fontSize: 20 }}>
          <span>
            <span style={{ fontFamily: FONT_MONO, fontWeight: 700 }}>auto</span> 模型自行决定
          </span>
          <span style={{ color: C.inkFaint }}>·</span>
          <span>
            <span style={{ fontFamily: FONT_MONO, fontWeight: 700 }}>required</span> 必须调
          </span>
          <span style={{ color: C.inkFaint }}>·</span>
          <span>
            <span style={{ fontFamily: FONT_MONO, fontWeight: 700 }}>none</span> 禁止调
          </span>
        </div>
      </SketchBox>

      {/* 右侧：贯穿案例 */}
      <SketchBox
        x={1060}
        y={762}
        w={760}
        h={146}
        p={panD}
        seed="s3-pan-d"
        fill={C.card}
        stroke={C.ink}
        inner={{ padding: "10px 22px", display: "flex", flexDirection: "column", gap: 3 }}
      >
        <div style={{ fontSize: 20, fontWeight: 700, color: C.accent }}>贯穿案例</div>
        <div style={{ fontSize: 20, color: C.ink }}>user：每天早上 8 点提醒我喝水</div>
        <div style={{ fontSize: 19, color: C.inkSoft }}>
          ② 调用意图（08:00，每天）→ ③ 校验并创建 → ④ 已创建
        </div>
        <div style={{ fontSize: 19, color: C.ink }}>⑤ 「好嘞，每天 8 点提醒你喝水」</div>
      </SketchBox>

      <Captions caps={CAPS} />
    </AbsoluteFill>
  );
};
