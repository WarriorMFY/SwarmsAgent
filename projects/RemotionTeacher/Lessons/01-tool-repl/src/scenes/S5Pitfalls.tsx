import React from "react";
import { AbsoluteFill, useCurrentFrame } from "remotion";
import { C, FONT_MONO } from "../theme";
import { SketchBox } from "../components/Sketch";
import { Captions, SceneHeader } from "../components/Chrome";
import { Cap, P } from "../lib/anim";

const CAPS: Cap[] = [
  { from: 0, to: 130, text: "工程侧最容易踩的四个坑" },
  { from: 130, to: 320, text: "一、契约含糊：触发条件和禁止场景没写清 → 该调不调、不该调乱调" },
  { from: 320, to: 540, text: "二、参数不校验：模型给的参数只是文本，可能带瑕疵或越界" },
  { from: 540, to: 760, text: "三、错误不回传：执行失败也要作为工具结果告诉模型，让它自纠" },
  { from: 760, to: 960, text: "四、忘了回写：多轮上下文直接断片" },
  { from: 960, to: 1080, text: "再加两条：模型只提议，权限校验永远在程序侧；调用循环要有上限" },
  { from: 1080, to: 1200, text: "验证方法：低随机性 + 用例集，把契约当代码来回归测试" },
];

const CARDS = [
  {
    idx: "01",
    title: "契约含糊",
    cons: "该调不调 / 不该调乱调",
    note: "触发条件、禁止场景、缺信息动作没写清，或与 system 指令冲突",
    at: 70,
  },
  {
    idx: "02",
    title: "参数不校验",
    cons: "幻觉格式打爆程序",
    note: "模型给的是文本：容错解析 + 边界检查，失败要能兜住",
    at: 330,
  },
  {
    idx: "03",
    title: "错误不回传",
    cons: "模型失去自纠机会",
    note: "执行失败也要作为工具结果回传，把失败原因告诉模型",
    at: 550,
  },
  {
    idx: "04",
    title: "忘了回写",
    cons: "多轮上下文断片",
    note: "每条消息按序落历史；重开会话只保留 system 设定",
    at: 770,
  },
];

export const S5Pitfalls: React.FC = () => {
  const frame = useCurrentFrame();

  return (
    <AbsoluteFill>
      <SceneHeader no="05" title="工程侧的踩坑清单" tag="校验 · 容错 · 兜底 · 评测" />

      {CARDS.map((c, i) => {
        const col = i % 2;
        const row = Math.floor(i / 2);
        const x = col === 0 ? 120 : 980;
        const y = 176 + row * 268;
        return (
          <SketchBox
            key={c.idx}
            x={x}
            y={y}
            w={820}
            h={240}
            p={P(frame, c.at, 26)}
            seed={`s5-card-${i}`}
            fill={C.card}
            stroke={C.ink}
            inner={{
              padding: "20px 28px",
              display: "flex",
              flexDirection: "column",
              justifyContent: "center",
              gap: 9,
            }}
          >
            <div style={{ display: "flex", alignItems: "baseline", gap: 14 }}>
              <span
                style={{
                  fontFamily: FONT_MONO,
                  fontSize: 23,
                  fontWeight: 700,
                  color: C.accent,
                }}
              >
                {c.idx}
              </span>
              <span style={{ fontSize: 34, fontWeight: 700 }}>{c.title}</span>
            </div>
            <div style={{ fontSize: 31, fontWeight: 700, color: C.ink }}>
              <span style={{ color: C.red, marginRight: 8 }}>→</span>
              {c.cons}
            </div>
            <div style={{ fontSize: 22, color: C.inkSoft, lineHeight: 1.4 }}>{c.note}</div>
          </SketchBox>
        );
      })}

      <SketchBox
        x={120}
        y={724}
        w={1680}
        h={72}
        p={P(frame, 970, 22)}
        seed="s5-strip-1"
        fill={C.accentSoft}
        stroke={C.accent}
        inner={{
          display: "flex",
          alignItems: "center",
          justifyContent: "center",
          fontSize: 25,
          fontWeight: 700,
          color: C.ink,
        }}
      >
        安全边界：模型只提议，执行与权限校验永远在程序侧 · 循环上限：防止反复调用同一工具
      </SketchBox>

      <SketchBox
        x={120}
        y={818}
        w={1680}
        h={72}
        p={P(frame, 1090, 22)}
        seed="s5-strip-2"
        fill={C.ink}
        stroke={C.ink}
        inner={{
          display: "flex",
          alignItems: "center",
          justifyContent: "center",
          fontSize: 25,
          fontWeight: 700,
          color: C.paper,
        }}
      >
        回归验证：低随机性 + 用例集（缺信息 / 给全 / 闲聊 / 取消·修改）× 重复跑
      </SketchBox>

      <Captions caps={CAPS} />
    </AbsoluteFill>
  );
};
