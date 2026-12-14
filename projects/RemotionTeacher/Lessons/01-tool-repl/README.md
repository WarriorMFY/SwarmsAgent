# 01 · 模型调用工具（Function Calling 协议速通）

线条教学视频 · 1920×1080 · 30fps · 4 分 30 秒（8100 帧）· 无配音，硬字幕要点。

- 课程大纲：`课程大纲.md`（第 3 版，面向 4 年经验、正在补 AI 知识的程序员）
- 视觉风格：Excalidraw 手绘技术白板风；第 3 幕协议时序图；第 4 幕等宽消息日志卡片流

## 常用命令

```powershell
npm install
npx remotion compositions                                   # 列出 Composition
npx remotion still ToolCallLesson out/f0150.png --frame=150
npx remotion render ToolCallLesson out/tool-call-lesson.mp4
npx remotion studio                                        # 预览（默认 3000 端口）
```

## 结构

| 文件 | 作用 |
| --- | --- |
| `src/Root.tsx` | 注册 `ToolCallLesson`：1920×1080 / 30fps / 8100 帧 |
| `src/Video.tsx` | 7 幕 Sequence 编排 + 淡入淡出 + 全局进度条 |
| `src/scenes/S0Title.tsx` | 片头 0:00–0:10 |
| `src/scenes/S1MentalModel.tsx` | 01 心智模型 0:10–0:55 |
| `src/scenes/S2Contract.tsx` | 02 契约定界 0:55–1:50 |
| `src/scenes/S3Sequence.tsx` | 03 协议时序 ★ 1:50–3:00 |
| `src/scenes/S4State.tsx` | 04 无状态 / 有状态 3:00–3:40 |
| `src/scenes/S5Pitfalls.tsx` | 05 踩坑清单 3:40–4:20 |
| `src/scenes/S6Summary.tsx` | 06 小结口诀 4:20–4:30 |
| `src/components/Sketch.tsx` | 手绘框、箭头、标签 |
| `src/components/Chrome.tsx` | 纸底、页眉、底部字幕、全局进度条 |
| `src/lib/anim.ts` / `rough.ts` | 帧进度工具 / 确定性手绘路径 |
