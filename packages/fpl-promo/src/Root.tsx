import { Composition } from 'remotion';
import { Clip01, CLIP01_FRAMES, Clip01Props } from './clip01/Clip01';
import { Clip01v5Intro, INTRO_FRAMES } from './clip01v5/Intro';
import { Clip01v5IntroB, INTRO_FRAMES_B } from './clip01v5/IntroB';
import { Clip01v5, CLIP01V5_FRAMES, Clip01v5Props } from './clip01v5/Clip01v5';

export const Root: React.FC = () => (
  <>
    <Composition id="Clip01" component={Clip01} defaultProps={{ withSound: false } as Clip01Props} durationInFrames={CLIP01_FRAMES} fps={30} width={1080} height={1920} />
    <Composition id="Clip01v5Intro" component={Clip01v5Intro} durationInFrames={INTRO_FRAMES} fps={30} width={1080} height={1920} />
    <Composition id="Clip01v5IntroB" component={Clip01v5IntroB} durationInFrames={INTRO_FRAMES_B} fps={30} width={1080} height={1920} />
    <Composition id="Clip01v5" component={Clip01v5} defaultProps={{ withSound: false } as Clip01v5Props} durationInFrames={CLIP01V5_FRAMES} fps={30} width={1080} height={1920} />
  </>
);
