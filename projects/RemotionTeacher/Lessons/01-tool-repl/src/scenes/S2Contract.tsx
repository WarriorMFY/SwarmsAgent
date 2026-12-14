import React from "react";
import { AbsoluteFill, useCurrentFrame } from "remotion";
import { C, FONT_MONO } from "../theme";
import { SketchBox, Tag } from "../components/Sketch";
import { Captions, SceneHeader } from "../components/Chrome";
import { Cap, Ease, P } from "../lib/anim";

const CAPS: Cap[] = [
  { from: 0, to: 150, text: "工具定义，本质上是一份写给模型的『接口文档』" },
  { from: 150, to: 330, text: "name：协议里的工具标识，模型靠它指代要调用的工具" },
  { from: 330, to: 470, text: "description 是行为边界，不是介绍文案——拆成三件事来写" },
  { from: 470, to: 620, text: "一、何时调用：触发条件写清楚，“当且仅当……”" },
  { from: 620, to: 760, text: "二、何时禁止：取消、修改、闲聊一律不要调用" },
  { from: 760, to: 920, text: "三、关键信息缺失：先用自然语言追问，不要自己编造参数" },
  { from: 920, to: 1100, text: "parameters 用 Schema 收窄：类型、格式、枚举、必填项" },
  { from: 1100, to: 1260, text: "能枚举就不给自由文本；工具只收结构化参数，内容留在历史" },
  { from: 1260, to: 1400, text: "模型看不到你的代码——它只读这张说明卡" },
  { from: 1400, to: 1530, text: "工具调得准不准，一半取决于契约质量，而不是模型本身" },
  { from: 1530, to: 1650, text: "小结：契约定边界——写得越清楚，模型的调用行为越稳" },
];

const ColHead: React.FC<{
  x: number;
  y: number;
  name: string;
  op: number;
  children?: React.ReactNode;
}> = ({ x, y, name, op, children }) => (
  <div
    style={{
      position: "absolute",
      left: x,
      top: y,
      display: "flex",
      alignItems: "center",
      gap: 12,
      opacity: op,
    }}
  >
    <span style={{ fontFamily: FONT_MONO, fontSize: 34, fontWeight: 700, color: C.ink }}>
      {name}
    </span>
    {children}
  </div>
);

const DescRow: React.FC<{
  idx: number;
  title: string;
  titleColor: string;
  body: string;
  p: number;
}> = ({ idx, title, titleColor, body, p }) => (
  <SketchBox
    x={545}
    y={315 + idx * 135}
    w={670}
    h={115}
    p={p}
    seed={`s2-desc-${idx}`}
    fill={C.card}
    stroke={C.ink}
    inner={{
      display: "flex",
      flexDirection: "column",
      justifyContent: "center",
      gap: 8,
      padding: "0 22px",
    }}
  >
    <span style={{ fontSize: 26, fontWeight: 700, color: titleColor }}>{title}</span>
    <span style={{ fontSize: 23, color: C.ink, lineHeight: 1.35 }}>{body}</span>
  </SketchBox>
);

const ParamRow: React.FC<{
  y: number;
  name: string;
  type: string;
  detail: string;
  p: number;
  seed: string;
}> = ({ y, name, type, detail, p, seed }) => (
  <SketchBox
    x={1265}
    y={y}
    w={520}
    h={108}
    p={p}
    seed={seed}
    fill={C.card}
    stroke={C.ink}
    inner={{
      display: "flex",
      flexDirection: "column",
      justifyContent: "center",
      gap: 8,
      padding: "0 18px",
    }}
  >
    <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
      <span style={{ fontFamily: FONT_MONO, fontSize: 23, fontWeight: 700, color: C.accent }}>
        {name}
      </span>
      <Tag text={type} mono size={17} bg="#e8e4da" color={C.inkSoft} />
      <Tag text="必填" size={17} bg={C.redSoft} color={C.red} />
    </div>
    <div style={{ fontSize: 21, color: C.inkSoft }}>
      格式 / 取值：<span style={{ fontFamily: FONT_MONO, fontSize: 20, color: C.ink }}>{detail}</span>
    </div>
  </SketchBox>
);

export const S2Contract: React.FC = () => {
  const frame = useCurrentFrame();
  const card = P(frame, 0, 40);

  return (
    <AbsoluteFill>
      <SceneHeader no="02" title="契约定界" tag="工具定义 = 写给模型的接口文档" />

      {/* 外层卡片 */}
      <SketchBox x={100} y={164} w={1720} h={648} p={card} seed="s2-card" fill={C.card} />

      {/* 顶部小标 */}
      <div
        style={{
          position: "absolute",
          left: 140,
          top: 182,
          display: "flex",
          alignItems: "center",
          gap: 14,
          opacity: Ease(frame, 20, 18),
        }}
      >
        <Tag text="TOOL CONTRACT" mono size={17} bg={C.accentSoft} color={C.accent} />
        <span style={{ fontSize: 23, color: C.inkSoft }}>工具定义 = 一份写给模型的接口文档</span>
      </div>

      {/* 分隔虚线 */}
      <div
        style={{
          position: "absolute",
          left: 520,
          top: 234,
          height: 470,
          borderLeft: `2px dashed ${C.inkFaint}`,
          opacity: Ease(frame, 180, 20),
        }}
      />
      <div
        style={{
          position: "absolute",
          left: 1240,
          top: 234,
          height: 470,
          borderLeft: `2px dashed ${C.inkFaint}`,
          opacity: Ease(frame, 880, 20),
        }}
      />

      {/* 第 1 栏 name */}
      <ColHead x={140} y={238} name="name" op={Ease(frame, 150, 18)} />
      <div
        style={{
          position: "absolute",
          left: 140,
          top: 290,
          fontSize: 22,
          color: C.inkSoft,
          opacity: Ease(frame, 180, 18),
        }}
      >
        模型回复里用它指代工具
      </div>
      <SketchBox
        x={140}
        y={345}
        w={350}
        h={78}
        p={P(frame, 220, 24)}
        seed="s2-name-chip"
        fill={C.blueSoft}
        stroke={C.blue}
        inner={{
          display: "flex",
          alignItems: "center",
          justifyContent: "center",
          fontFamily: FONT_MONO,
          fontSize: 29,
          fontWeight: 700,
          color: C.blue,
        }}
      >
        create_reminder
      </SketchBox>
      <SketchBox
        x={140}
        y={455}
        w={350}
        h={230}
        p={P(frame, 1100, 24)}
        seed="s2-hint"
        fill={C.paper}
        stroke={C.inkFaint}
        inner={{
          display: "flex",
          flexDirection: "column",
          justifyContent: "center",
          gap: 8,
          padding: "0 20px",
          fontSize: 22,
          lineHeight: 1.5,
          color: C.inkSoft,
        }}
      >
        <span style={{ fontWeight: 700, color: C.ink }}>工具只收结构化参数：</span>
        <span>何时触发 · 是否重复</span>
        <span style={{ marginTop: 8 }}>提醒内容留在对话历史里，</span>
        <span>不塞进参数。</span>
      </SketchBox>

      {/* 第 2 栏 description */}
      <ColHead x={545} y={238} name="description" op={Ease(frame, 330, 18)}>
        <Tag text="行为边界" size={19} bg={C.accent} color="#fff" />
      </ColHead>
      <DescRow
        idx={0}
        title="① 何时调用"
        titleColor={C.accent}
        body="当且仅当用户明确要在未来某个时刻收到提醒时调用"
        p={P(frame, 470, 24)}
      />
      <DescRow
        idx={1}
        title="② 何时禁止"
        titleColor={C.red}
        body="取消 / 修改 / 闲聊 → 不要调用"
        p={P(frame, 620, 24)}
      />
      <DescRow
        idx={2}
        title="③ 缺信息时"
        titleColor={C.blue}
        body="先自然语言追问『几点提醒？』—— 不要自己编时间"
        p={P(frame, 760, 24)}
      />

      {/* 第 3 栏 parameters */}
      <ColHead x={1270} y={238} name="parameters" op={Ease(frame, 920, 18)}>
        <Tag text="JSON Schema" mono size={17} bg="#e8e4da" color={C.inkSoft} />
      </ColHead>
      <div
        style={{
          position: "absolute",
          left: 1272,
          top: 298,
          fontFamily: FONT_MONO,
          fontSize: 18,
          color: C.inkFaint,
          opacity: Ease(frame, 960, 16),
        }}
      >
        参数名 · 类型 · 格式/枚举 · 必填
      </div>
      <ParamRow
        y={335}
        name="remind_at"
        type="string"
        detail="YYYY-MM-DD HH:MM"
        p={P(frame, 990, 24)}
        seed="s2-param-1"
      />
      <ParamRow
        y={462}
        name="recurrence"
        type="enum"
        detail="once | daily | weekly"
        p={P(frame, 1055, 24)}
        seed="s2-param-2"
      />
      <div
        style={{
          position: "absolute",
          left: 1270,
          top: 596,
          width: 505,
          fontSize: 22,
          lineHeight: 1.5,
          color: C.inkSoft,
          opacity: Ease(frame, 1100, 18),
        }}
      >
        能用枚举就不给自由文本；格式写清、必填标明、范围越窄越稳。
      </div>

      {/* 底部横幅 */}
      <SketchBox
        x={135}
        y={722}
        w={1650}
        h={64}
        p={P(frame, 1260, 24)}
        seed="s2-banner"
        fill={C.accentSoft}
        stroke={C.accent}
        inner={{
          display: "flex",
          alignItems: "center",
          justifyContent: "center",
          fontSize: 28,
          fontWeight: 700,
          color: C.ink,
        }}
      >
        模型看不到你的代码 —— 它只读这张卡 · 契约越清楚，行为越稳
      </SketchBox>

      <Captions caps={CAPS} />
    </AbsoluteFill>
  );
};
