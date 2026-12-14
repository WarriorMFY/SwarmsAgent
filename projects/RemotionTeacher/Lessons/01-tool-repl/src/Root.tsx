import React from "react";
import { Composition } from "remotion";
import { MainVideo } from "./Video";

export const RemotionRoot: React.FC = () => {
  return (
    <Composition
      id="ToolCallLesson"
      component={MainVideo}
      durationInFrames={8100}
      fps={30}
      width={1920}
      height={1080}
    />
  );
};
