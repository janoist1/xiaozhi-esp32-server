"""Cut the reusable parts out of the board pictures: core/board/art/part-*.svg.

  python tools/board_parts.py page.html                 write a page that measures the parts; open it in a browser
  python tools/board_parts.py --boxes boxes.json        write the part files from the JSON text shown on that page
  python tools/board_parts.py --shapes                  measure every part and pose with the installed Chrome: core/board/art/shapes.json

Each part is a `<g id="part-NAME">` of a picture. Run again after changing a picture."""
import json
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

ART = Path(__file__).resolve().parents[1] / "core/board/art"
SVG = "http://www.w3.org/2000/svg"
# Part -> picture. Which emoji a part stands for is in static/board.js. Parts that are not listed were drawn on their own.
PARTS = {
    "sun": "story-meadow", "cloud": "story-meadow",
    "pine": "story-forest", "flower": "story-meadow", "rose": "story-castle", "mushroom": "story-forest",
    "house": "story-yard", "castle": "story-castle", "mountain": "story-mountain", "sailboat": "story-sea",
    "shell": "story-sea", "moon": "story-night", "star": "story-night", "abacus": "learn-numbers",
    "apple": "learn-numbers", "bulb": "quiz-tech", "candle": "quiz-history", "compass": "quiz-world",
    "earth": "learn-earth", "gear": "quiz-tech", "heart": "learn-body", "laptop": "learn-digital",
    "magnifier": "quiz-animals", "microscope": "quiz-science", "palette": "quiz-arts", "robot": "learn-digital",
    "scroll": "quiz-history", "shield": "quiz-history", "seedling": "quiz-nature", "teddy": "quiz-body",
    "telescope": "quiz-space", "temple": "learn-history", "suitcase": "quiz-world", "gift": "riddle-objects",
    "child": "learn-body",
}
MEASURE = """<pre id=out></pre><script>
const boxes = {};
for (const g of document.querySelectorAll('g[id^="part-"]')) {
  const box = g.getBBox(), key = g.closest("svg").dataset.name + " " + g.id.slice(5);
  boxes[key] = [box.x, box.y, box.width, box.height];
}
out.textContent = JSON.stringify(boxes);
</script>"""


def pictures():
    return [path for path in sorted(ART.glob("*.svg")) if not path.name.startswith("part-")]


def page():
    return "".join(path.read_text(encoding="utf-8").replace("<svg ", f'<svg data-name="{path.stem}" ', 1) for path in pictures()) + MEASURE


def cut(boxes):
    ET.register_namespace("", SVG)
    for name, picture in PARTS.items():
        group = ET.parse(ART / f"{picture}.svg").getroot().find(f".//{{{SVG}}}g[@id='part-{name}']")
        x, y, w, h = boxes[f"{picture} {name}"]
        side = max(w, h) * 1.04
        view = " ".join(f"{n:.1f}" for n in (x - (side - w) / 2, y - (side - h) / 2, side, side))
        root = ET.Element(f"{{{SVG}}}svg", viewBox=view)
        root.append(group)
        del group.attrib["id"]
        group.attrib.pop("transform", None)
        group.tail = None
        text = ET.tostring(root, encoding="unicode")
        if "url(" in text:
            raise ValueError(f"{name}: a part must not use gradients")
        (ART / f"part-{name}.svg").write_text(re.sub(r">\s+<", "><", text) + "\n", encoding="utf-8")


def shapes():
    """What is drawn in the square of a part, in percent: left, top, right, bottom. The server puts feet on the ground with it."""
    sys.path.insert(0, str(ART.parents[2]))
    from core.board import faces, poses
    from core.board.pictures import made
    from core.board.validation import ART as files
    from playwright.sync_api import sync_playwright

    pictures = {name[4:].strip("-"): "part-" + name[4:].strip("-") for name in files if name.startswith(("part-", "set-"))} | {"bed": "part-bed"}
    pictures |= {f"{name}-{pose}": f"part-{name}-{pose}" for name in faces.FACES for pose in poses.able(name)}
    page = "".join(made(name).replace("<svg ", f'<svg data-name="{key}" ', 1) for key, name in pictures.items())
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="chrome")
        tab = browser.new_page()
        tab.set_content(page)
        found = tab.evaluate("""() => Object.fromEntries([...document.querySelectorAll("svg[data-name]")].map(svg => {
            const box = svg.getBBox(), view = svg.viewBox.baseVal, cut = n => Math.min(100, Math.max(0, Math.round(n)));
            return [svg.dataset.name, [cut((box.x - view.x) / view.width * 100), cut((box.y - view.y) / view.height * 100),
                cut((box.x + box.width - view.x) / view.width * 100), cut((box.y + box.height - view.y) / view.height * 100)]]; }))""")
        browser.close()
    rows = (f'"{name}": {json.dumps(box)}' for name, box in sorted(found.items()))
    (ART / "shapes.json").write_text("{\n" + ",\n".join(rows) + "\n}\n", encoding="utf-8")


if __name__ == "__main__":
    if sys.argv[1] == "--shapes":
        shapes()
    elif sys.argv[1] == "--boxes":
        cut(json.loads(Path(sys.argv[2]).read_text(encoding="utf-8")))
    else:
        Path(sys.argv[1]).write_text(page(), encoding="utf-8")
