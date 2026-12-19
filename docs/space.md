# Cut a five-second space montage

![The Sun, the TESS spacecraft and Earth in sequence](images/shots.webp)

The [montage graph](../examples/montage.ff) trims three shots to two seconds
each. A half-second dissolve and a half-second wipe bring the edit to five
seconds. [Inspect the transitions](video.md#seeking-and-timing) or
[see the looping GIF and storyboard](../examples/README.md#one-edit-three-outputs).

## Sources

These excerpts use [public-domain visuals from NASA’s Scientific Visualization Studio](https://science.nasa.gov/svs/svs-faq/).
The edit drops all source audio and uses the [demo soundtrack](../examples/montage.py).

| Shot | NASA source | Visualization credit | Extract |
| --- | --- | --- | --- |
| Sun | [The Active Sun from SDO, 211 Ångstroms](https://science.nasa.gov/svs/the-active-sun-from-sdo-211-angstroms/) | Tom Bridgman | 12–15 s, center crop |
| TESS | [TESS Beauty Pass Animation](https://science.nasa.gov/svs/tess-beauty-pass-animation/) | Chris Meaney | 4–7 s |
| Earth | [One Year in the Life of Earth](https://science.nasa.gov/svs/one-year-in-the-life-of-earth/) | Joycelyn Thomson Jones and Kayvon Sharghi | 22–25 s |

## Recreate the preview

Start at the repository root with the [recipe prerequisites](../examples/README.md#media-recipes)
installed and a fresh `build/space` directory. The downloads total about
225 MB. Allow another gigabyte for the lossless extracts.

```sh
mkdir -p build/space
base=https://assets.science.nasa.gov/content/dam/science/cds/svs
curl -fL "$base/a000000/a003900/a003982/SDOAIA211A_Jewelbox_HD1080.mp4" -o build/space/sun.mp4
curl -fL "$base/a020000/a020200/a020260/Tess-4k-stars_1080p.mp4" -o build/space/tess.mp4
curl -fL "$base/a010000/a012300/a012312/12312_EPIC_EarthTimelapse-1920-MASTER_large.mp4" -o build/space/earth.mp4

ffmpeg -ss 12 -i build/space/sun.mp4 -t 3 -an -vf crop=1060:596 -c:v ffv1 build/space/sun.mkv
ffmpeg -ss 4 -i build/space/tess.mp4 -t 3 -an -c:v ffv1 build/space/pass.mkv
ffmpeg -ss 22 -i build/space/earth.mp4 -t 3 -an -c:v ffv1 build/space/globe.mkv
```

Generate the music, run the edit, then sample the finished file.

```sh
python -c 'from pathlib import Path; from examples.montage import soundtrack; soundtrack(Path("build/space/music.wav"))'
intercut run examples/montage.ff --probe-inputs --no-overwrite \
  --set first=build/space/sun.mkv --set second=build/space/pass.mkv \
  --set third=build/space/globe.mkv --set music=build/space/music.wav \
  --set out=build/space/montage.mp4
python -m examples.use_cases --input build/space/montage.mp4 \
  --case gif --case storyboard --output build/space/recipes
```

Play `build/space/montage.mp4` for the full 24 fps edit with audio.
Open `build/space/recipes/preview.gif` for the silent 10 fps loop.
