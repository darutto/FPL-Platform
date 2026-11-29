import { Config } from '@remotion/cli/config';

Config.setVideoImageFormat('jpeg');
Config.setJpegQuality(95);
Config.setCodec('h264');
Config.setCrf(16);

// public/: the logo is committed; captures (public/clip-NN/) and audio (public/assets/sfx/) are local.
Config.setPublicDir('public');
