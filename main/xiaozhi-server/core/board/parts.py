"""What the parts of a drawing are: which picture stands for an emoji, how large the thing is beside a child, and where it belongs.

The lookup is: a picture of ours (part-*), then one taken over from Microsoft Fluent Emoji (set-*, tools/board_set.py), then the emoji font of the
viewer's device. A new picture needs its file in art/, a line here, and a run of tools/board_parts.py --shapes."""
import json
import re
from pathlib import Path

ART = Path(__file__).parent / "art"
# Kind, then "picture emojis height" with the height of a child as 100. A "-" has no picture yet, but its place and size are known.
#   figure: somebody with a face. stand: other living things and objects on the ground. back: stands farther away, behind the others.
#   far: on the horizon. road: drives. food: goes on a table. sky, fly, water: up there, in the air, on the water. plain: a sign or a thing that is only itself.
TABLE = {
    "figure": "child 👦🧒 100, girl 👧 100, princess 👸 112, man 👨 138, woman 👩 132, robot 🤖 95, teddy 🧸 60, cat 🐱🐈 62, dog 🐶🐕 72, fox 🦊 68, bear 🐻 125, "
              "rabbit 🐰🐇 66, dragon 🐲🐉 175, dinosaur 🦖 190, unicorn 🦄 135, snowman ⛄☃ 105",
    "stand": "longneck 🦕 260, flower 🌺 42, rose 🌹 34, tulip 🌷 36, blossom 🌸 36, daisy 🌼 36, mushroom 🍄 34, seedling 🌱 34, herb 🌿 40, ball ⚽ 26, gift 🎁 44, "
             "suitcase 🧳 50, candle 🕯 28, bed 🛏 90, telescope 🔭 85, - 🐘 210, - 🦒 260, - 🐴🐎🐄🐂🐃🦓🐪🐫🦌 150, - 🐮🦁🐯🐅🐆🦍 115, - 🐷🐖🐑🐏🐐🦘🐺 80, "
             "- 🐔🐓🦆🦢🐧🦃🐿🦔🐢🐭🐁🐸🐹 40, - 🌻🌵 70, - 🏀🏐🏈🎾🪨 28, - 🪑 80, - 👮🧑👵👴👱🧔🤴🧙🧚🧜🦸👷 130, - 👶 60, - ⛺ 130",
    "back": "tree 🌳 260, pine 🌲🎄 260, house 🏠🏡 270, castle 🏰 430, temple 🏛 330, school 🏫 340, skyscraper 🏢🏙 520, - 🌴 240, - 🏥🏪🏨🏦🏬🏭⛪🕌 330",
    "far": "mountain 🏔⛰ 0, volcano 🌋 0",
    "road": "car 🚗 78, fireengine 🚒 118, - 🚕🚓🚙🏎 78, - 🚌🚎🚐🚑🚚🚛🚜 125, - 🚲🛵🏍🛴 75",
    "food": "apple 🍎 20, bread 🍞 26, milk 🥛 24, egg 🍳 24, - 🍏🍐🍊🍋🍌🍉🍇🍓🍒🍑🍍🥝🍅🥕🌽🥐🥖🥨🧀🥚🥞🧇🍔🍟🍕🌭🥪🍝🍜🍲🥣🥗🍿🍰🎂🧁🥧🍪🍩🍫🍯☕🍵🧃🥤🍽🫖 25",
    "sky": "sun ☀🌞 0, cloud ☁ 0, raincloud 🌧 0, moon 🌕 0, crescent 🌙 0, star ⭐🌟 0, rainbow 🌈 0, - 🌛🌜🌝⛅🌤🌥🌦⛈🌩🌨✨ 0",
    "fly": "butterfly 🦋 30, - 🐦🦅🦉🦜🐝🐞🦇🎈🪁✈🚁🛸🕊 30",
    "water": "sailboat ⛵ 170, shark 🦈 130, - 🐟🐠🐡🐬🐳🐋🐙🦑 60, - 🚤🛶🚢🛥 100",
    "plain": "abacus 🧮 0, bulb 💡 0, compass 🧭 0, earth 🌍🌎🌏 0, gear ⚙ 0, heart ❤ 0, laptop 💻 0, magnifier 🔍 0, microscope 🔬 0, palette 🎨 0, scroll 📜 0, "
             "shield 🛡 0, shell 🐚 0, rocket 🚀 0, snore 💤 0",
}
SET = {"crescent", "herb", "volcano", "bread", "milk", "egg"}  # the pictures that come from the set
EMOJIS, KINDS, HEIGHTS = {}, {}, {}  # emoji -> picture, kind and height
for _kind, _rows in TABLE.items():
    for _name, _emojis, _height in (row.split() for row in _rows.split(", ")):
        for _emoji in _emojis.replace("\ufe0f", ""):
            KINDS[_emoji], HEIGHTS[_emoji] = _kind, int(_height)
            if _name != "-":
                EMOJIS[_emoji] = _name
SHAPES = json.loads((ART / "shapes.json").read_text(encoding="utf-8"))  # picture -> left, top, right and bottom of what is drawn, in percent of its square
FONT = (6, 6, 94, 94)  # an emoji of the device
TONES = {"🏻": "light", "🏼": "light", "🏽": "medium", "🏾": "dark", "🏿": "dark"}
TONED = ("child", "girl", "princess", "man", "woman")


def plain(emoji):
    return re.sub("[\ufe0f\U0001f3fb-\U0001f3ff]", "", emoji)


def picture(emoji):
    """The name of the picture for an emoji, a child or a grown-up in its skin tone ("child-dark"), or None: the device draws it."""
    name, tone = EMOJIS.get(plain(emoji)), re.search("[\U0001f3fb-\U0001f3ff]", emoji)
    if not name or tone and name not in TONED:
        return None
    return f"{name}-{TONES[tone[0]]}" if tone else name


def file(name):
    return ("set-" if name in SET else "part-") + name
