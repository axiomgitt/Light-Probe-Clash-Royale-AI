"""Gem prices on the challenge / tournament screens: what may be tapped, and what never.

    picture -> gem icon on a green or yellow button -> Windows OCR -> Offer(price) or the reason why not

Nothing here taps. Every doubt gives "no": a price is only given when the gem icon is seen on the button, the page
says it is a challenge or a tournament, the button says enter / continue, no shop word or real money is on the page,
and several readings of the number agree with each other and with the number of digits drawn.
The colours were measured on real pictures (gem counter, green price buttons, Battle button). No real picture of a
challenge entry was available when this was written: a screen that looks different is refused, not guessed.
"""
from __future__ import annotations

import io
import re
import unicodedata
from typing import Callable, NamedTuple

import numpy as np

TOP_BAR = 0.08          # above this: the player's own gem counter


class Button(NamedTuple):
    box: tuple[int, int, int, int]      # x0, y0, x1, y1 in pixels of the picture
    gem: tuple[int, int, int, int]
    clean: bool                         # shaped like one button


class Offer(NamedTuple):
    price: int
    x: int
    y: int
    button: Button


# ----------------------------------------------------------------------------- colours
def _rgb(shot) -> np.ndarray:
    w, h, px = shot
    return np.frombuffer(px, dtype=np.uint8, count=w * h * 4).reshape((h, w, 4))[:, :, :3]


def _split(a: np.ndarray):
    a = a.astype(np.int16)
    return a[..., 0], a[..., 1], a[..., 2]


def _gem(a: np.ndarray) -> np.ndarray:          # 43 % of the gem icon, 0.2 % at most of a green price button in gold
    r, g, b = _split(a)
    return (g >= 110) & (b <= 40) & (r >= 20) & (r * 2 <= g + 10)


def _green(a: np.ndarray) -> np.ndarray:
    r, g, b = _split(a)
    return (g >= 180) & (r <= 130) & (b >= 45) & (b <= 135) & (g - r >= 90) & (g - b >= 90)


def _yellow(a: np.ndarray) -> np.ndarray:
    r, g, b = _split(a)
    return (r >= 225) & (g >= 140) & (g <= 215) & (b <= 80)


def _ink(a: np.ndarray) -> np.ndarray:          # the white of the game's letters
    return a.min(axis=2) > 200


def _parts(mask: np.ndarray, near: int = 1) -> list[tuple[int, int, int, int, int]]:
    """Connected parts of a mask: (x0, y0, x1, y1, cells). `near`: cells this close belong together."""
    todo = {(int(y), int(x)) for y, x in zip(*np.nonzero(mask))}
    steps = [(dy, dx) for dy in range(-near, near + 1) for dx in range(-near, near + 1) if dy or dx]
    out = []
    while todo:
        stack, ys, xs = [todo.pop()], [], []
        while stack:
            y, x = stack.pop()
            ys.append(y)
            xs.append(x)
            for dy, dx in steps:
                p = (y + dy, x + dx)
                if p in todo:
                    todo.remove(p)
                    stack.append(p)
        out.append((min(xs), min(ys), max(xs) + 1, max(ys) + 1, len(xs)))
    return out


def gem_buttons(shot) -> list[Button]:
    """Every green or yellow button with a gem on it, the counter at the top of the screen left out."""
    a = _rgb(shot)
    h, w = a.shape[:2]
    s = max(1, w // 225)
    small = a[::s, ::s]
    gem, fill = _gem(small), _green(small) | _yellow(small)
    gem[: int(TOP_BAR * h / s)] = False
    if not gem.any():
        return []
    fills, out = None, []
    for x0, y0, x1, y1, cells in _parts(gem, near=2):
        if not (0.012 * w <= (x1 - x0) * s <= 0.11 * w and 0.012 * w <= (y1 - y0) * s <= 0.11 * w) \
                or cells < 0.15 * (x1 - x0) * (y1 - y0):
            continue
        m = 5
        ay, ax = max(0, y0 - m), max(0, x0 - m)
        ring = fill[ay:y1 + m, ax:x1 + m].copy()
        ring[y0 - ay:y1 - ay, x0 - ax:x1 - ax] = False
        if ring.sum() < 0.25 * (ring.size - (x1 - x0) * (y1 - y0)):
            continue
        fills = _parts(fill) if fills is None else fills
        gx, gy = (x0 + x1) / 2, (y0 + y1) / 2
        around = [p for p in fills if p[0] <= gx <= p[2] and p[1] <= gy <= p[3]]
        gem_box = (x0 * s, y0 * s, x1 * s, y1 * s)
        if not around:
            out.append(Button(gem_box, gem_box, False))
            continue
        bx0, by0, bx1, by1, n = max(around, key=lambda p: p[4])
        clean = (0.12 * w <= (bx1 - bx0) * s <= 0.75 * w and 0.03 * h <= (by1 - by0) * s <= 0.11 * h
                 and n >= 0.35 * (bx1 - bx0) * (by1 - by0))
        out.append(Button((bx0 * s, by0 * s, min(w, bx1 * s), min(h, by1 * s)), gem_box, clean))
    whole = [b for b in out if b.clean]
    return [b for b in out if b.clean or not any(_edge_speck(b, c, w, 3 * s) for c in whole)]


def _edge_speck(b: Button, whole: Button, w: int, near: int) -> bool:
    """A few dark green pixels on the border of a button, not a second price: a real gem is as big as the other one."""
    (x0, y0, x1, y1), (gx0, gy0, gx1, gy1), (bx0, by0, bx1, by1) = b.gem, whole.gem, whole.box
    size = max(x1 - x0, y1 - y0)
    return (size <= 0.025 * w and size * 2 <= max(gx1 - gx0, gy1 - gy0)
            and x0 <= bx1 + near and x1 >= bx0 - near and y0 <= by1 + near and y1 >= by0 - near)


def price_near(shot, x: int, y: int) -> bool:
    """A tap at (x, y) would land on a button that costs something: green, or with a gem on it. The game's own free
    buttons (Play Again, OK, Battle, Close) are yellow or blue."""
    a = _rgb(shot)
    h, w = a.shape[:2]

    def part(dx: float, dy: float) -> np.ndarray:
        return a[max(0, int(y - dy * h)):int(y + dy * h) + 1, max(0, int(x - dx * w)):int(x + dx * w) + 1]
    if not part(0.06, 0.018).size:
        return True
    return bool(_green(part(0.06, 0.018)).mean() >= 0.30 or _gem(part(0.17, 0.035)).mean() >= 0.01)


def on_gem_button(shot, x: int, y: int) -> bool:
    return any(b.box[0] <= x <= b.box[2] and b.box[1] <= y <= b.box[3] for b in gem_buttons(shot))


def plain_spot(shot, x: int, y: int) -> bool:
    """No button of any colour around (x, y), and no gem button on the whole picture."""
    a = _rgb(shot)
    h, w = a.shape[:2]
    part = a[max(0, int(y - 0.05 * h)):int(y + 0.05 * h) + 1, max(0, int(x - 0.2 * w)):int(x + 0.2 * w) + 1]
    r, g, b = _split(part)
    blue = (b > 200) & (r < 140) & (g > 110) & (g < 215)
    return bool((_green(part) | _yellow(part) | blue).mean() < 0.03 and not gem_buttons(shot))


def no_button(shot, x: int, y: int) -> bool:
    """No green or yellow button around (x, y), and no gem button on the whole picture. The page itself may be blue."""
    a = _rgb(shot)
    h, w = a.shape[:2]
    part = a[max(0, int(y - 0.05 * h)):int(y + 0.05 * h) + 1, max(0, int(x - 0.2 * w)):int(x + 0.2 * w) + 1]
    return bool((_green(part) | _yellow(part)).mean() < 0.03 and not gem_buttons(shot))


# ----------------------------------------------------------------------------- words
_FOLD = str.maketrans({"r": "a", "n": "a", "0": "o", "l": "i", "1": "i", "!": "i", "|": "i", "b": "t",
                       "\u0131": "i", "\u0111": "d"})      # the Turkish i without a dot, the Vietnamese d with a bar
_MONEY = re.compile(r"[€$£¥₩₹₽]|\d[.,]\d\d(?!\d)|\b(?:eur|usd|gbp|chf|cad)\b", re.I)

_PRICED = re.compile(r"[€$£¥₩₹₽]\s?\d|\d\s?[€$£¥₩₹₽]|\d[.,]\d\d(?!\d)|\b(?:eur|usd|gbp|chf|cad)\b", re.I)     # a "$" alone is a misread


def fold(text: str) -> str:
    """The letters Windows OCR mixes up in the game's font become one (Rejouer is read "Rejouen", battle "bamle")."""
    text = unicodedata.normalize("NFD", text.lower())
    return "".join(c for c in text if unicodedata.category(c) != "Mn").translate(_FOLD)


def _any(words: list[str], known: tuple[str, ...]) -> bool:
    """One of the words starts with a known one ("$" at its end: is exactly it). A known text of several words, or in
    an alphabet without spaces, is looked for in the whole text: Windows OCR cuts it anywhere."""
    folded = [fold(re.sub(r"^\W+", "", w)) for w in words]
    whole = re.sub(r"\s", "", fold("".join(words)))
    for text in known:
        f = fold(text)
        if " " in text or not f.isascii():
            if f.replace(" ", "") in whole:
                return True
        elif f.endswith("$"):
            if f[:-1] in folded:
                return True
        elif any(w.startswith(f) for w in folded):
            return True
    return False


# The words of the game's own text file (TID_BATTLE, TID_BUTTON_RESTART, TID_IAP_OFFER...), in its 21 languages:
# English, French, German, Spanish, Italian, Dutch, Norwegian, Turkish, Japanese, Korean, Russian, Arabic, Portuguese,
# Chinese (two), Persian, Indonesian, Malay, Thai, Finnish, Vietnamese.
CHALLENGE = ("défi", "challenge", "tournoi", "tournament",
             "herausfor", "desafío", "desafio", "sfida", "sfide", "uitdaging", "utfordring", "spesialutfordring", "mücadele",
             "チャレンジ", "도전", "испытани", "تحد", "挑战", "挑戰", "چالش", "tantangan", "cabaran", "ท้าทาย",
             "haaste", "suurhaaste", "erikoishaaste", "مبارزه", "thử thách",
             "turnier", "torneo", "tornei", "torneio", "toernooi", "turnering", "turnuva", "大会", "토너먼트", "турнир",
             "بطول", "锦标赛", "聯賽", "مسابقه", "turnamen", "pertandingan", "ทัวร์นาเมนต์", "turnau", "giải đấu")
BATTLE = ("combat", "battle",
          "kämpf", "kampf", "kamp$", "batalla", "battaglia", "batalha", "vecht", "gevecht", "savaş", "バトル", "전투", "бой",
          "معركة", "对战", "對戰", "نبرد", "tempur", "pertempur", "ต่อสู้", "taistel", "chiến đấu", "trận chiến")
ENTER = ("entrer", "entrez", "entrée", "enter", "participer", "continue", "rejoindre", "join", "réessayer", "retry", "recommencer",
         "restart", "redémar", "rejouer", "reprendre", "try again", "play again",
         # join
         "beitret", "beitritt", "teilnehmen", "unirse", "unisciti", "aansluiten", "meedoen", "bli med", "katıl", "参加", "참가",
         "가입", "участвовать", "вступить", "الانضمام", "participar", "entrar", "加入", "پیوستن", "ikut$", "gabung", "sertai",
         "เข้าร่วม", "liity", "tham gia", "gia nhập",
         # continue
         "weiter", "continua", "doorgaan", "doorspelen", "fortsett", "devam", "続ける", "계속하기", "продолжить", "المتابعة",
         "继续", "繼續", "ادامه", "lanjut", "teruskan", "ไปต่อ", "jatka", "tiếp tục",
         # restart, try again, play again
         "neustart", "reiniciar", "riavvia", "opnieuw", "start på nytt", "yeniden", "再起動", "재시작", "перезапустить",
         "إعادة", "重启", "重啟", "شروع مجدد", "mulai", "mula semula", "รีสตาร์ท", "käynnistä", "khởi động",
         "neuer versuch", "erneut", "reintentar", "riprova", "prøv igjen", "tekrar", "リトライ", "再試行", "다시", "재시도", "попроб",
         "повторить", "tente nov", "tentar", "再试", "再試", "重试", "重試", "دوباره", "سعی مجدد", "coba lagi", "cuba lagi",
         "cuba semula", "ลอง", "yritä", "thử lại", "jugar de nuevo", "gioca ancora", "spill på nytt", "再戦", "играть",
         "اللعب", "jogar", "再来", "再來", "بازی مجدد", "main lagi", "main sekali", "เล่นอีก", "pelaa", "chơi lại") + BATTLE
SHOP = ("offre", "offer", "magasin", "shop", "acheter", "achat", "buy$", "purchase", "pack", "passer", "skip",
        "améliorer", "upgrade",
        "angebot", "oferta", "aanbieding", "tilbud", "teklif", "オファー", "특별 상품", "акция", "عرض", "特惠", "پیشنهاد", "penawaran", "tawaran",
        "ข้อเสนอ", "tarjous", "ưu đãi",
        "tienda", "negozio", "winkel", "butikk", "dükkan", "ショップ", "상점", "магазин", "المتجر", "loja", "商店", "فروشگاه", "toko$",
        "kedai", "ร้านค้า", "kauppa", "cửa hàng",
        "kaufen", "comprar", "acquista", "kopen", "kjøp", "satın al", "購入", "구매", "купить", "شراء", "购买", "購買", "خرید", "beli$", "ซื้อ", "osta$",
        "überspringen", "omitir", "salta$", "overslaan", "hopp over", "atla$", "スキップ", "건너뛰기", "пропустить", "تخط", "pular$",
        "跳过", "跳過", "رد کردن", "lewati", "langkau", "ohita", "bỏ qua",
        "verbessern", "mejorar", "migliora", "upgraden", "oppgrader", "yükselt", "アップグレード", "업그레이드", "улучшить", "ترقية",
        "melhorar", "升级", "升級", "ارتقاء", "tingkatkan", "naik taraf", "päivitä", "อัปเกรด", "nâng cấp")


def _png(im) -> bytes:
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


def _forms(a: np.ndarray) -> list[tuple[bytes, float]]:
    """A cut-out in the forms Windows OCR reads best (see session_rules._variants), each with its scale."""
    from PIL import Image, ImageFilter
    ink = Image.fromarray(np.where(_ink(a), 0, 255).astype(np.uint8))
    plain = Image.fromarray(a)
    out = []
    for im, k in ((ink, 1.0), (ink, 1.5), (ink, 2.5), (plain, 2.0)):
        pad = Image.new(im.mode, (im.width + 80, im.height + 80), "white" if im is ink else tuple(int(v) for v in a[0, 0]))
        pad.paste(im, (40, 40))
        big = pad.resize((int(pad.width * k), int(pad.height * k)), Image.LANCZOS)
        out.append((_png(big.filter(ImageFilter.GaussianBlur(1.0)) if im is ink and k > 1 else big), k))
    return out


Ocr = Callable[[bytes], "tuple[list[dict], int]"]


def _read(a: np.ndarray, ocr: Ocr) -> list[list[dict]]:
    """The words of a cut-out, one list for each form, boxes in its own pixels."""
    out = []
    for png, k in _forms(a):
        words, _ = ocr(png)
        out.append([{"t": str(w.get("t", "")), "x": float(w["x"]) / k - 40, "y": float(w["y"]) / k - 40,
                     "w": float(w["w"]) / k, "h": float(w["h"]) / k} for w in words])
    return out


def _page_words(shot, ocr: Ocr) -> list[str]:
    w, h, _ = shot
    from PIL import Image
    words, _ = ocr(_png(Image.fromarray(_rgb(shot))))
    return [str(t.get("t", "")) for t in words if float(t["y"]) > 0.06 * h]      # above: MuMu's own debug line


def _price(words: list[dict]) -> tuple[int, dict] | None:
    """The only number of a button, or None. A number that is not a plain one (3/12, x20, 2h) counts as a second one."""
    nums = [w for w in words if re.search(r"\d", w["t"])]
    if len(nums) != 1:
        return None
    text = nums[0]["t"].replace("O", "0").replace("o", "0")
    return (int(text), nums[0]) if re.fullmatch(r"[1-9]\d{0,3}", text) else None


def _digits_agree(cut: np.ndarray, gem: tuple[int, int, int, int], price: int, box: dict) -> bool:
    """The white shapes on the line of the price are its digits, all of them, and nothing else: OCR once read a real
    "1 450" as "450"."""
    y0, y1 = int(box["y"]), int(box["y"] + box["h"])
    if y1 - y0 < 8 or y0 < 0:
        return False
    ink = _ink(cut)[y0:y1].copy()
    ink[:, max(0, gem[0] - 6):gem[2] + 6] = False
    shapes = [p for p in _parts(ink) if p[4] >= 0.02 * (y1 - y0) ** 2 and p[3] - p[1] >= 0.5 * (y1 - y0)]
    return (len(shapes) == len(str(price))
            and all(p[0] >= box["x"] - 6 and p[2] <= box["x"] + box["w"] + 6 for p in shapes))


def read_offer(shot, ocr: Ocr, battle_area: tuple[float, float, float, float] | None = None) -> tuple[Offer | None, str]:
    """(entry or continue offer, "") or (None, reason in plain English). `battle_area`: given on the Battle page only,
    the place of its big button. A challenge that is over shows "Restart" and its price there, and the page does not
    say that it is a challenge: the place is the proof, whatever the language of the game. Its word is only looked at
    for a shop offer, its price is read on the line of the gem, and the offers around it change nothing."""
    buttons = gem_buttons(shot)
    if len(buttons) != 1 or not buttons[0].clean:
        return None, "no gem button" if not buttons else "several gem prices" if len(buttons) > 1 else "odd gem button"
    b = buttons[0]
    x0, y0, x1, y1 = b.box
    page = _page_words(shot, ocr)
    cut = _rgb(shot)[y0:y1, x0:x1]
    reads = _read(cut, ocr)
    on_button = [w["t"] for words in reads for w in words]
    everything = page + on_button
    if _MONEY.search(" ".join(page)) or _MONEY.search(" ".join(on_button)):
        return None, "real money on the screen"
    w, h = shot[0], shot[1]
    main = (battle_area is not None and (battle_area[0] - 0.01) * w <= x0 and x1 <= (battle_area[2] + 0.01) * w
            and (battle_area[1] - 0.01) * h <= y0 and y1 <= (battle_area[3] + 0.01) * h)
    if _any(on_button if main else everything, SHOP):
        return None, "this looks like a shop offer"
    if not main and not _any(everything, CHALLENGE):
        return None, "this is not a known challenge or tournament screen"
    if not main and not _any(on_button, ENTER):
        return None, "the gem button does not say enter or continue"
    if main:
        g0, g1 = b.gem[1] - y0, b.gem[3] - y0
        reads = [[t for t in words if g0 - 8 <= t["y"] + t["h"] / 2 <= g1 + 8] for words in reads]
    # one form that reads another number, or only a part of it, is enough to refuse
    prices = [_price(words) for words in reads if any(re.search(r"\d", w["t"]) for w in words)]
    if len(prices) < 2 or None in prices or len({p[0] for p in prices}) != 1:
        return None, "the gem price could not be read"
    price, box = prices[0]
    gem = (b.gem[0] - x0, b.gem[1] - y0, b.gem[2] - x0, b.gem[3] - y0)
    if not all(_digits_agree(cut, gem, price, p[1]) for p in prices):
        return None, "the gem price could not be read"
    return Offer(price, (x0 + x1) // 2, (y0 + y1) // 2, b), ""


def same_page(before, after) -> bool:
    return before[:2] == after[:2] and bool(
        np.abs(_rgb(before)[::8, ::8].astype(np.int16) - _rgb(after)[::8, ::8]).mean() <= 15)


def unchanged(before, after, button: Button) -> bool:
    """The picture taken just before the tap still shows the same page and the same price as the one that was read."""
    if not same_page(before, after):
        return False
    a, b = _rgb(before), _rgb(after)
    x0, y0, x1, y1 = button.box
    ink_a, ink_b = _ink(a[y0:y1, x0:x1]), _ink(b[y0:y1, x0:x1])
    gem_a, gem_b = _gem(a[y0:y1, x0:x1]), _gem(b[y0:y1, x0:x1])
    return bool(((ink_a ^ ink_b) | (gem_a ^ gem_b)).mean() <= 0.01)


def _cut(shot, box: tuple[float, float, float, float]) -> np.ndarray:
    w, h = shot[0], shot[1]
    return _rgb(shot)[int(box[1] * h):int(box[3] * h), int(box[0] * w):int(box[2] * w)]


def no_price(shot, box: tuple[float, float, float, float]) -> bool:
    """No gem button on the page, no gem and no green in `box`. The text of a free Battle button may change by itself."""
    cut = _cut(shot, box)
    return not gem_buttons(shot) and bool(_gem(cut).mean() < 0.002 and _green(cut).mean() < 0.02)


def free_battle(shot, box: tuple[float, float, float, float], ocr: Ocr, *, challenge: bool = False,
                home: bool = False) -> bool:
    """The yellow button in `box` (parts of the screen) says Battle and shows no price. With `challenge`, the page
    must also say that it is a challenge or a tournament. `home`: the home page, where the button may show the gem of
    an event reward and the rest of the page may show offers."""
    if not home and not no_price(shot, box):
        return False
    texts = [w["t"] for words in _read(_cut(shot, box), ocr) for w in words]
    if not _any(texts, BATTLE) or _PRICED.search(" ".join(texts)) or any(re.fullmatch(r"\d+", t) for t in texts):
        return False
    if home:
        return True
    page = _page_words(shot, ocr)
    return not (_PRICED.search(" ".join(page)) or _any(page, SHOP)) and (not challenge or _any(page, CHALLENGE))


def plain_button(shot, box: tuple[float, float, float, float], ocr: Ocr) -> bool:
    """The button in `box` has a text without any number, the page shows no price and no word of the shop."""
    if not no_price(shot, box):
        return False
    texts = [w["t"] for words in _read(_cut(shot, box), ocr) for w in words]
    if not any(re.search(r"[^\W\d_]", t) for t in texts) or any(re.search(r"\d", t) for t in texts):
        return False
    everything = texts + _page_words(shot, ocr)
    return not (_PRICED.search(" ".join(everything)) or _any(everything, SHOP))
