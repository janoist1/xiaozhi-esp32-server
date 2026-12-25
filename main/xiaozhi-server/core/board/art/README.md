# Style sheet: Mikrobi board pictures

How the pictures are used: `ai-robot/docs/BOARD.md`, "Pictures". Every `*.svg` here is public. Drawn for this project by Codex (gpt-6.3-astra, high)
from this sheet. Claude drew the four plain backdrops (sky, room, space, underwater), `story-city.svg`, `part-tree.svg`, the characters except the robot,
the child and the teddy, and the skyscraper, rainbow, rocket, fire engine, car, butterfly,
blossom, daisy, shark, tulip, ball, rain cloud, bed, school, snore, man, woman, long-necked dinosaur, table, town house and `story-lake.svg`.
The `set-*.svg` come from Microsoft Fluent Emoji (MIT, `LICENSE-fluent-emoji.txt`), made flat and warmer by `tools/board_set.py`, never by hand.

**Lookup.** `../parts.py` knows every emoji: a picture of ours, then one of the set, then the font of the device, with its kind and natural height.
Ordinary things may come from the set. Characters, buildings and backdrops are ours. After a new part or pose run `tools/board_parts.py --shapes`:
`../stage.py` puts feet on the ground with the measured boxes in `shapes.json`. A new backdrop needs its ground and horizon there.

Audience: children and teenagers 4-16, on a phone (picture about 330 px wide) and a tablet. Warm, clever, not babyish.

**Format.** One standalone SVG per picture: `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 800 600">`, no width/height, 5-14 KB, at most 16 KB.
Allowed elements only: svg, defs, linearGradient, radialGradient, stop, g, path, circle, ellipse, rect, line, polyline, polygon.
Styling only with presentation attributes. No style attribute or element, class, filter, mask, clipPath, pattern, use, image, text, script, link, animation, comment.
References only as `url(#id)` to a gradient of the same file. Numbers with at most one decimal.

**Composition.** The background fills the entire 800x600 (the page rounds the corners). One clear focus that takes 50-70% of the height, 2-3 depth
layers, nothing important within 30 px of the edge. Must read at 330 px width: no detail smaller than 6 units, no hairlines.

**Line.** No black outlines. Shapes are separated by colour. Where a detail needs a line: 5-8 units, round caps and joins, a darker shade of its fill.

**Form.** Slightly chunky, rounded, friendly geometry with natural silhouettes built from good Bézier curves, never a pile of raw circles and
rectangles. Every main object has three tones: base, one shade shape on the lower right, one light shape on the upper left. Soft contact shadow
under standing objects: ellipse #0E3B36 at opacity .18.

**Light.** Warm, from the upper left, the same in every picture.

**Palette** (tints and shades between neighbours are fine):
deep green #0F3D38, board green #1F6B5C, leaf #4FA66A, spring #9BD07A, mint #DFF4E9, sky #A9DDEB, sky deep #4AA8C7, cyan accent #38E1FF,
night #1B2A52, violet #7C6BC4, cream #FFF6E0, sand #F3D9A4, sun #FFC93C, sun light #FFE58A, orange #F4893B, coral #E8604C, berry #B83A5B,
rose #F6B7B0, brown #8A5535, dark brown #54331F, stone #A9B4B8, slate #5B6C78, ink #163935, white #FFFEFA. Skin tones: #F6CDA6, #D9A066, #8D5A3B.
The pictures sit on a very light or on a dark green page, so the background must never be near-white or near-black at the edges.

**Faces.** Small ink oval eyes with a white glint, a simple smile, soft rose cheeks. Animals keep real anatomy cues, simplified.

**Moods.** A character has its eyes, brows, cheeks and mouth in one `<g id="face">` without inner groups; nose, muzzle and whiskers stay outside. The plain
picture smiles a little. `../faces.py` replaces the group by a happy, sad, surprised, angry or sleepy face: a new character needs one line there with
the places of eyes and mouth, its emoji in `CHARACTERS`, a row in `../parts.py`, and its emoji in `DRAWING`. The skin of a person uses only
the four colours of one tone in `SKIN`, because the server swaps them for other tones. The robot, the child and the teddy are cut from
pictures, so change the group there, too. Vehicles face left, like their emojis.

**Poses.** `../poses.py` draws the bed around any character: a new one needs the place of its chin in `SLEEPERS`. For `kick` a figure has its leg on the right,
with shoe and trouser leg, in one `<g id="leg">` without inner groups, and its turn in `KICKERS`. A backdrop with a day sky names the sky gradient `sky`,
the glow `glow` or `dawn`, and has its sun in `part-sun` and its clouds in `part-cloud*`, because the rainy version is made from it (`WET`, `SUNNY`).

The other poses (run, sit, wave, jump, hold) are put together in `../figures.py` from the groups `head`, `tail`, `body`, `wings`, `paw-l`, `paw-r` (animals) or
`head`, `neck`, `torso`, `foot`, `mane` (robot, people) and from limbs drawn there. One line of angles is a pose for everybody of a build. A tail in its own group wags.

**Light on parts.** `../pictures.py` recolours a part for night, evening, rain and winter. What glows is in `GLOW`; the colours of window panes are in `WINDOWS`.

**Never:** letters (only 💤 is a row of Z, light with a dark edge, so that it reads on the night sky), digits, question marks, flags, logos, known characters, weapons in use, anything frightening.

**Reusable parts.** An object that could be used alone in other pictures (sun, cloud, tree, house, animal, person, vehicle, tool...) is one complete
group `<g id="part-NAME">` that contains the whole object without its ground shadow, uses flat fills and opacity only (no gradients), and is
not covered by other objects. Put transforms on an outer g, not inside the part.
