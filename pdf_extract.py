#!/usr/bin/env python3
"""Извлечение текста из цифрового PDF (чистый Python, без pip-зависимостей).

Поддержка: FlateDecode-потоки, страницы через /Pages-дерево, операторы Tj/TJ/'/",
шрифты WinAnsiEncoding и Identity-H с ToUnicode CMap (bfchar/bfrange),
разбиение на строки по координате Y.

Использование: python3 pdf_extract.py file.pdf [out.txt]
"""
import re
import sys
import zlib

# ---------- Разбор объектов PDF ----------

OBJ_RE = re.compile(rb'(\d+)\s+(\d+)\s+obj\b')


def split_objects(data: bytes):
    """Возвращает {num: raw_bytes_тела_объекта}."""
    objs = {}
    for m in OBJ_RE.finditer(data):
        num = int(m.group(1))
        start = m.end()
        end = data.find(b'endobj', start)
        if end == -1:
            continue
        objs[num] = data[start:end]
    return objs


def get_stream(body: bytes):
    """Возвращает декодированный поток объекта или None."""
    m = re.search(rb'stream\r?\n', body)
    if not m:
        return None
    raw = body[m.end():]
    end = raw.rfind(b'endstream')
    if end != -1:
        raw = raw[:end]
    head = body[:m.start()]
    if b'/FlateDecode' in head:
        try:
            return zlib.decompress(raw)
        except zlib.error:
            # иногда мусор в конце — пробуем покачать сколько можно
            d = zlib.decompressobj()
            try:
                return d.decompress(raw, 10 * len(raw))
            except zlib.error:
                return None
    return raw


def ref_nums(body: bytes, key: bytes):
    """Значения ключа вида /Key [N 0 R ...] или /Key N 0 R -> список номеров."""
    m = re.search(re.escape(key) + rb'\s*(\[[^\]]*\]|[0-9]+\s+0\s+R)', body)
    if not m:
        return []
    return [int(n) for n in re.findall(rb'(\d+)\s+\d+\s+R', m.group(1))]


# ---------- ToUnicode CMap ----------

def parse_tounicode(stream: bytes):
    """{код символа (int) -> unicode-строка}."""
    cmap = {}
    for block in re.findall(rb'beginbfchar(.*?)endbfchar', stream, re.S):
        for src, dst in re.findall(rb'<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>', block):
            cmap[int(src, 16)] = bytes.fromhex(dst.decode()).decode('utf-16-be', 'replace')
    for block in re.findall(rb'beginbfrange(.*?)endbfrange', stream, re.S):
        for lo, hi, dst_hex, dst_arr in re.findall(
            rb'<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>\s*(?:<([0-9A-Fa-f]+)>|\[([^\]]*)\])', block
        ):
            dst = dst_hex or b''
            lo_i, hi_i = int(lo, 16), int(hi, 16)
            if dst_hex:
                base = bytes.fromhex(dst_hex.decode())
                if len(base) == 2:
                    start_u = int.from_bytes(base, 'big')
                    for i in range(lo_i, min(hi_i, lo_i + 65535) + 1):
                        cmap[i] = chr(start_u + i - lo_i)
                else:
                    # многосимвольный dst — только для начального кода
                    cmap[lo_i] = base.decode('utf-16-be', 'replace')
            elif dst_arr:
                arr = re.findall(rb'<([0-9A-Fa-f]+)>', dst_arr)
                for j, h in enumerate(arr):
                    cmap[lo_i + j] = bytes.fromhex(h.decode()).decode('utf-16-be', 'replace')
    return cmap


WINANSI_EXTRA = {0x80: '\u20ac', 0x82: '\u201a', 0x83: '\u0192', 0x84: '\u201e',
                 0x85: '\u2026', 0x86: '\u2020', 0x87: '\u2021', 0x88: '\u02c6',
                 0x89: '\u2030', 0x8a: '\u0160', 0x8b: '\u2039', 0x8c: '\u0152',
                 0x8e: '\u017d', 0x91: '\u2018', 0x92: '\u2019', 0x93: '\u201c',
                 0x94: '\u201d', 0x95: '\u2022', 0x96: '\u2013', 0x97: '\u2014',
                 0x98: '\u02dc', 0x99: '\u2122', 0x9a: '\u0161', 0x9b: '\u203a',
                 0x9c: '\u0153', 0x9e: '\u017e', 0x9f: '\u0178'}


def winansi(b: int) -> str:
    if b in WINANSI_EXTRA:
        return WINANSI_EXTRA[b]
    try:
        return bytes([b]).decode('cp1252')
    except UnicodeDecodeError:
        return chr(b) if 32 <= b < 127 else ''


# ---------- Токенизация содержимого страницы ----------

STR_PAT = rb'\((?:\\.|[^\\()])*\)|<[0-9A-Fa-f\s]+>'
STR_RE = re.compile(STR_PAT)


def unescape_pdf_string(s: bytes) -> bytes:
    out = bytearray()
    i = 0
    while i < len(s):
        c = s[i]
        if c == 0x5c and i + 1 < len(s):
            n = s[i + 1]
            mp = {0x6e: 10, 0x72: 13, 0x74: 9, 0x62: 8, 0x66: 12,
                  0x28: 0x28, 0x29: 0x29, 0x5c: 0x5c}
            if n in mp:
                out.append(mp[n]); i += 2; continue
            if 0x30 <= n <= 0x37:  # октальная
                oct_s = s[i + 1:i + 4]
                j = 0
                while j < len(oct_s) and 0x30 <= oct_s[j] <= 0x37:
                    j += 1
                out.append(int(oct_s[:j], 8) & 0xFF); i += 1 + j; continue
            i += 2
            continue
        out.append(c); i += 1
    return bytes(out)


def decode_string(raw: bytes, two_byte: bool, cmap: dict):
    if raw.startswith(b'<'):
        hexs = re.sub(rb'\s', b'', raw[1:-1])
        if len(hexs) % 2:
            hexs += b'0'
        data = bytes.fromhex(hexs.decode())
    else:
        data = unescape_pdf_string(raw[1:-1])
    out = []
    if two_byte:
        for i in range(0, len(data) - 1, 2):
            code = (data[i] << 8) | data[i + 1]
            out.append(cmap.get(code, ''))
    else:
        for b in data:
            if cmap and b in cmap:
                out.append(cmap[b])
            else:
                out.append(winansi(b))
    return ''.join(out)


def extract_page(stream: bytes, fonts: dict):
    """Список (y, x, text) фрагментов текста страницы.

    Линейный сканер токенов с учётом позиционирующих операторов
    Tm / Td / TD / TL / T* и выводом текста на Tj / TJ / ' / ".
    """
    frags = []
    cur_font = None
    pending_name = None   # последнее имя (/FontName) перед Tf
    pending_str = None    # последняя строка перед оператором вывода
    pending_arr = None    # последний массив [...] перед TJ
    numlist = []          # операнды-числа с момента последнего оператора
    tm_x, tm_y = 0.0, 0.0
    leading = 0.0

    token_re = re.compile(
        rb'\[[^\]]*\]'                       # массив (TJ) — целиком
        + b'|' + STR_PAT                     # строка () или <>
        + rb'|(-?\d*\.?\d+)'                 # число
        + rb'|/(\w+)'                        # имя ресурса
        + rb"|([A-Za-z'\"]{1,2})",           # оператор
    )

    def show(text):
        if text:
            frags.append((tm_y, tm_x, text))

    for m in token_re.finditer(stream):
        tok = m.group(0)
        num, name, op = m.group(1), m.group(2), m.group(3)
        if op is None and num is None and name is None:
            # строка или массив — запоминаем как операнд
            if tok.startswith(b'['):
                pending_arr = tok
            else:
                pending_str = tok
            continue

        if name is not None:
            pending_name = name.decode()
            continue

        if num is not None:
            try:
                numlist.append(float(num))
            except ValueError:
                pass
            continue

        # --- оператор ---
        two_byte = bool(cur_font and cur_font[0] == 'id')
        cmap = (cur_font[1] if cur_font else {}) or {}

        if op == b'Tf':
            cur_font = fonts.get(pending_name) if pending_name else None
        elif op == b'Tm' and len(numlist) >= 6:
            tm_x, tm_y = numlist[-2], numlist[-1]
        elif op in (b'Td', b'TD') and len(numlist) >= 2:
            tm_x += numlist[-2]
            tm_y += numlist[-1]
            if op == b'TD':
                leading = -numlist[-1]
        elif op == b'TL' and numlist:
            leading = numlist[-1]
        elif op == b'T*':
            tm_y -= leading
        elif op in (b'Tj', b"'", b'"'):
            if op == b"'":
                tm_y -= leading
            if pending_str is not None:
                show(decode_string(pending_str, two_byte, cmap))
        elif op == b'TJ':
            if pending_arr is not None:
                txt = ''.join(
                    decode_string(part, two_byte, cmap)
                    for part in STR_RE.findall(pending_arr[1:-1])
                )
                show(txt)

        # сброс операндов после оператора
        numlist.clear()
        pending_str = None
        pending_arr = None
    return frags


def dict_after(body, key):
    """Возвращает байты inline-словаря <<...>> после ключа (с учётом вложенности) или None."""
    m = re.search(re.escape(key) + rb'\s*<<', body)
    if not m:
        return None
    i = m.end() - 2  # позиция первого '<'
    depth = 0
    while i < len(body) - 1:
        two = body[i:i + 2]
        if two == b'<<':
            depth += 1; i += 2
        elif two == b'>>':
            depth -= 1; i += 2
            if depth == 0:
                return body[m.end() - 2:i]
        else:
            i += 1
    return None


def main():
    path = sys.argv[1]
    data = open(path, 'rb').read()
    objs = split_objects(data)

    # шрифты: num -> ('id'|'ansi', cmap)
    fonts_by_num = {}
    for num, body in objs.items():
        if b'/Font' not in body or b'/Subtype' not in body:
            continue
        two_byte = b'/Identity' in body
        cmap = {}
        tu = ref_nums(body, b'/ToUnicode')
        if tu and tu[0] in objs:
            st = get_stream(objs[tu[0]])
            if st:
                cmap = parse_tounicode(st)
        fonts_by_num[num] = ('id' if two_byte else 'ansi', cmap)

    def resources_of(body):
        """Тело словаря /Resources (инлайн или по ссылке)."""
        m = re.search(rb'/Resources\s+(\d+)\s+\d+\s+R', body)
        if m and int(m.group(1)) in objs:
            return objs[int(m.group(1))]
        d = dict_after(body, b'/Resources')
        if d is not None:
            # сам словарь включает внешние << >>; ищем вложенные внутри
            return d[2:-2]
        return b''

    def fonts_from_res(res_body):
        out = {}
        for m in re.finditer(rb'/Font\s*<<', res_body):
            d = dict_after(res_body[m.start():], b'/Font')
            if not d:
                continue
            for nm, fnum in re.findall(rb'/(\w+)\s+(\d+)\s+\d+\s+R', d[2:-2]):
                if int(fnum) in fonts_by_num:
                    out[nm.decode()] = fonts_by_num[int(fnum)]
        return out

    def walk(obj_num, fonts_ctx, depth=0):
        """Собирает (y,x,text)-фрагменты из объекта страницы/формы."""
        body = objs[obj_num]
        ctx = dict(fonts_ctx)
        res = resources_of(body) if b'/Resources' in body else b''
        if res:
            ctx.update(fonts_from_res(res))

        frags = []
        # содержимое страницы
        for cnum in ref_nums(body, b'/Contents'):
            st = get_stream(objs[cnum]) if cnum in objs else None
            if st:
                frags.extend(extract_page(st, ctx))
        # поток самой формы (XObject)
        is_form = re.search(rb'/Subtype\s*/Form', body) is not None
        if is_form:
            st = get_stream(body)
            if st:
                frags.extend(extract_page(st, ctx))

        # рекурсия во вложенные XObject-формы
        xo = dict_after(res or body, b'/XObject')
        if xo and depth < 5:
            for fnum in re.findall(rb'(\d+)\s+\d+\s+R', xo):
                fn = int(fnum)
                if fn in objs and re.search(rb'/Subtype\s*/Form', objs[fn]):
                    frags.extend(walk(fn, ctx, depth + 1))
        return frags

    page_nums = [n for n, b in objs.items()
                 if re.search(rb'/Type\s*/Page(?![a-zA-Z])', b)]

    out_lines = []
    for pn in sorted(page_nums):
        frags = walk(pn, {})
        rows = {}
        for y, x, txt in frags:
            key = round(y / 3.0)
            rows.setdefault(key, []).append((x, txt))
        for key in sorted(rows.keys(), reverse=True):
            parts = [t for _, t in sorted(rows[key], key=lambda p: p[0])]
            line = ''.join(parts).strip()
            if line:
                out_lines.append(line)
        out_lines.append('\f')

    text = '\n'.join(out_lines)
    if len(sys.argv) > 2:
        open(sys.argv[2], 'w', encoding='utf-8').write(text)
    else:
        sys.stdout.write(text)


if __name__ == '__main__':
    main()
