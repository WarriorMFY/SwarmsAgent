import React from "react";
import {
  AbsoluteFill,
  Sequence,
  interpolate,
  useCurrentFrame,
  useVideoConfig,
} from "remotion";
import { C, FONT_CN } from "./theme";
import { GlobalChrome, PaperBG } from "./components/Chrome";
import { S0Title } from "./scenes/S0Title";
import { S1MentalModel } from "./scenes/S1MentalModel";
import { S2Contract } from "./scenes/S2Contract";
import { S3Sequence } from "./scenes/S3Sequence";
import { S4State } from "./scenes/S4State";
import { S5Pitfalls } from "./scenes/S5Pitfalls";
import { S6Summary } from "./scenes/S6Summary";

const SCENES = [
  { Comp: S0Title, dur: 300 }, // 0:00 - 0:10
  { Comp: S1MentalModel, dur: 1350 }, // 0:10 - 0:55
  { Comp: S2Contract, dur: 1650 }, // 0:55 - 1:50
  { Comp: S3Sequence, dur: 2100 }, // 1:50 - 3:00
  { Comp: S4State, dur: 1200 }, // 3:00 - 3:40
  { Comp: S5Pitfalls, dur: 1200 }, // 3:40 - 4:20
  { Comp: S6Summary, dur: 300 }, // 4:20 - 4:30
];

const SceneFade: React.FC<{ dur: number; children: React.ReactNode }> = ({
  dur,
  children,
}) => {
  const frame = useCurrentFrame();
  const inn = interpolate(frame, [0, 8], [0, 1], {
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
  });
  const out = interpolate(frame, [dur - 10, dur], [1, 0], {
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
  });
  return <AbsoluteFill style={{ opacity: Math.min(inn, out) }}>{children}</AbsoluteFill>;
};

export const MainVideo: React.FC = () => {
  const frame = useCurrentFrame();
  const { durationInFrames } = useVideoConfig();

  let cursor = 0;
  const items = SCENES.map((s, i) => {
    const from = cursor;
    cursor += s.dur;
    return { ...s, from, i };
  });

  return (
    <AbsoluteFill style={{ backgroundColor: C.paper, fontFamily: FONT_CN, color: C.ink }}>
      <PaperBG />
      {items.map(({ Comp, dur, from, i }) => (
        <Sequence key={i} from={from} durationInFrames={dur}>
          <SceneFade dur={dur}>
            <Comp />
          </SceneFade>
        </Sequence>
      ))}
      <GlobalChrome frame={frame} duration={durationInFrames} />
    </AbsoluteFill>
  );
};
