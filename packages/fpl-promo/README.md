# fpl-promo

Remotion project for the app's short promo videos (1080x1920, 30 fps).

## What is in git

Code and the logo only. **Nothing else goes in git**: no app captures, audio, rendered videos or
planning documents (this repository is public).

| Local folder (gitignored) | Contents |
|---|---|
| `public/clip-NN/captures/` | Real app captures, 390x844 @3x |
| `public/assets/sfx/` | Music, SFX and voice (stock licences do not allow standalone files here) |
| `out/` | Renders |

## Run

```bash
npm ci
npx tsc --noEmit -p .
npx remotion still src/index.ts Clip01v5IntroB out/intro.png --frame=100
npx remotion render src/index.ts Clip01v5 out/clip01-v5.mp4 --props='{"withSound":true}' --concurrency=3
```

`Clip01v5IntroB` (the series' logo intro) needs only the logo. `Clip01` and `Clip01v5` also need
the clip 01 captures, and sound needs the files named in `src/clip01*/sound.ts` and `Clip01v5.tsx`.
