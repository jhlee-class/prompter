#!/usr/bin/env python3
"""숏폼 자동 편집: 무음·군말·NG 반복 컷 + 한글 자막 + 소리 크기 맞춤.

사용법:
  shortform-edit                       # ~/Downloads 의 가장 최근 영상
  shortform-edit 영상.mp4 --script 대본.txt
  shortform-edit 영상.mp4 --no-captions --dry-run

결과: ~/Movies/숏폼 편집/<원본이름>_편집.mp4 (+ .srt, 컷 목록 .txt)
"""
import argparse, difflib, json, os, re, subprocess, sys, tempfile, time
from pathlib import Path

BIN = Path.home() / '.local/bin'
FFMPEG, FFPROBE = str(BIN / 'ffmpeg'), str(BIN / 'ffprobe')
MODEL = 'mlx-community/whisper-large-v3-turbo'
OUT_DIR = Path.home() / 'Movies' / '숏폼 편집'
VIDEO_EXT = {'.mp4', '.mov', '.m4v', '.webm', '.mkv'}
FILLERS = {'어', '음', '엄', '으', '아', '어어', '음음', '흠', '그니까', '저기'}


def log(*a):
    print(*a, flush=True)


def run(cmd, **kw):
    r = subprocess.run(cmd, capture_output=True, text=True, **kw)
    if r.returncode:
        sys.exit('명령 실패: ' + ' '.join(cmd[:4]) + '…\n' + r.stderr[-2000:])
    return r.stdout


def norm(s):
    return re.sub(r'[\s\.,!?…~·"\'“”‘’\-]+', '', s)


def sim(a, b):
    a, b = norm(a), norm(b)
    if not a or not b:
        return 0.0
    return difflib.SequenceMatcher(None, a, b).ratio()


def newest_video(folder):
    vids = [p for p in Path(folder).expanduser().iterdir() if p.suffix.lower() in VIDEO_EXT and not p.name.startswith('.')]
    if not vids:
        sys.exit(f'{folder} 에 영상이 없어요. 파일 경로를 직접 넣어 주세요.')
    return max(vids, key=lambda p: p.stat().st_mtime)


def probe(path):
    j = json.loads(run([FFPROBE, '-v', 'error', '-print_format', 'json', '-show_streams', '-show_format', str(path)]))
    v = next((s for s in j['streams'] if s['codec_type'] == 'video'), None)
    a = next((s for s in j['streams'] if s['codec_type'] == 'audio'), None)
    if not v:
        sys.exit('영상 트랙이 없어요.')
    if not a:
        sys.exit('소리 트랙이 없어요. 마이크 권한을 켜고 찍은 영상이 필요해요.')
    w, h = int(v['width']), int(v['height'])
    rot = 0
    for sd in v.get('side_data_list', []) or []:
        if 'rotation' in sd:
            rot = int(float(sd['rotation']))
    if abs(rot) in (90, 270):
        w, h = h, w
    return {'w': w, 'h': h, 'dur': float(j['format'].get('duration') or 0)}


def transcribe(wav, script_text):
    import mlx_whisper
    prompt = None
    if script_text:
        prompt = re.sub(r'\s+', ' ', script_text)[:200]
    return mlx_whisper.transcribe(
        str(wav), path_or_hf_repo=MODEL, language='ko', word_timestamps=True,
        initial_prompt=prompt, condition_on_previous_text=False, verbose=None)


def script_sentences(text):
    if not text:
        return []
    parts = re.split(r'(?<=[\.!?…])\s+|\n+', text)
    return [p.strip() for p in parts if norm(p)]


def sentence_units(segs):
    """위스퍼 구간을 문장 단위로 다시 나눈다 (마침표·물음표나 0.6초 넘는 쉼 기준)."""
    words = [w for s in segs for w in (s.get('words') or []) if w['word'].strip()]
    if not words:
        return [{'start': s['start'], 'end': s['end'], 'text': s['text'].strip(), 'words': []} for s in segs]
    units, cur = [], []
    for i, w in enumerate(words):
        cur.append(w)
        nxt = words[i + 1] if i + 1 < len(words) else None
        if not nxt or re.search(r'[\.\?!…]$', w['word'].strip()) or nxt['start'] - w['end'] > 0.6:
            units.append({'start': cur[0]['start'], 'end': cur[-1]['end'], 'words': cur,
                          'text': ''.join(x['word'] for x in cur).strip()})
            cur = []
    return units


def content(u):
    return norm(''.join(w['word'] for w in u['words'] if norm(w['word']) not in FILLERS)) if u['words'] else norm(u['text'])


def drop_retakes(units):
    """다시 말한 문장은 앞의 시도를 버린다: 뒤 3문장(20초) 안에 같은 말로 다시 시작하면 NG로 본다."""
    keep = [bool(content(u)) for u in units]
    for i, u in enumerate(units):
        na = content(u)
        if not na:
            continue
        for j in range(i + 1, min(len(units), i + 4)):
            v = units[j]
            if v['start'] - u['end'] > 20:
                break
            nb = content(v)
            if not nb:
                continue
            k = max(3, int(len(na) * 0.6))
            if (len(na) >= 4 and nb.startswith(na[:k])) or (sim(na, nb) > (0.85 if len(na) < 6 else 0.72)):
                keep[i] = False
                break
    return [u for u, k in zip(units, keep) if k], [u for u, k in zip(units, keep) if not k and content(u)]


def match_script(units, sents):
    for u in units:
        u['match'], u['score'] = -1, 0.0
        for k, t in enumerate(sents):
            r = sim(u['text'], t)
            if r > u['score']:
                u['match'], u['score'] = k, r


def speech_ranges(segs, keep_fillers, gap, pad, dur):
    """남길 시간 구간 목록: 단어 단위로, 긴 쉼은 줄이고 군말은 뺀다."""
    words = []
    for s in segs:
        for w in s.get('words') or []:
            t = w['word'].strip()
            if not keep_fillers and norm(t) in FILLERS:
                continue
            if w['end'] - w['start'] <= 0:
                continue
            words.append((max(0.0, w['start']), min(dur, w['end'])))
        if not s.get('words'):
            words.append((s['start'], s['end']))
    words.sort()
    out = []
    for a, b in words:
        a, b = max(0.0, a - pad), min(dur, b + pad)
        if out and a - out[-1][1] <= gap:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return [(a, b) for a, b in out if b - a > 0.15]


def remap(t, ranges):
    """원본 시각 → 편집본 시각 (빠진 곳이면 None)."""
    acc = 0.0
    for a, b in ranges:
        if t < a:
            return None
        if t <= b:
            return acc + t - a
        acc += b - a
    return None


def caption_lines(segs, sents, ranges, maxlen):
    caps = []
    for s in segs:
        ws = [w for w in (s.get('words') or []) if norm(w['word']) and norm(w['word']) not in FILLERS]
        if not ws:
            continue
        use_script = sents and s['score'] >= 0.6
        text = sents[s['match']] if use_script else ''.join(w['word'] for w in ws).strip()
        # 어절 단위로 maxlen 글자 이하 줄로 나눈다
        chunks, cur = [], ''
        for tok in text.split():
            if cur and len(cur) + 1 + len(tok) > maxlen:
                chunks.append(cur)
                cur = tok
            else:
                cur = (cur + ' ' + tok).strip()
        if cur:
            chunks.append(cur)
        t0 = remap(ws[0]['start'], ranges)
        t1 = remap(ws[-1]['end'], ranges)
        if t0 is None:
            t0 = next((remap(w['start'], ranges) for w in ws if remap(w['start'], ranges) is not None), None)
        if t1 is None:
            t1 = next((remap(w['end'], ranges) for w in reversed(ws) if remap(w['end'], ranges) is not None), None)
        if t0 is None or t1 is None or t1 <= t0:
            continue
        total = sum(len(norm(c)) for c in chunks) or 1
        t = t0
        for c in chunks:
            d = (t1 - t0) * len(norm(c)) / total
            caps.append((t, t + d, c))
            t += d
    return caps


def ts_srt(t):
    ms = int(round(t * 1000))
    return f'{ms // 3600000:02}:{ms // 60000 % 60:02}:{ms // 1000 % 60:02},{ms % 1000:03}'


def ts_ass(t):
    cs = int(round(t * 100))
    return f'{cs // 360000}:{cs // 6000 % 60:02}:{cs // 100 % 60:02}.{cs % 100:02}'


def write_ass(caps, path, size, ypos):
    marginv = int(1920 * (1 - ypos))
    head = f"""[Script Info]
ScriptType: v4.00+
PlayResX: 1080
PlayResY: 1920
WrapStyle: 2

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Cap,Apple SD Gothic Neo,{size},&H00FFFFFF,&H00FFFFFF,&H00000000,&H64000000,1,0,0,0,100,100,0,0,1,7,2,2,60,60,{marginv},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    with open(path, 'w', encoding='utf-8') as f:
        f.write(head)
        for a, b, t in caps:
            f.write(f'Dialogue: 0,{ts_ass(a)},{ts_ass(b)},Cap,,0,0,0,,{t}\n')


ICLOUD = Path.home() / 'Library/Mobile Documents/com~apple~CloudDocs'
WATCH_ROOT = (ICLOUD if ICLOUD.exists() else Path.home() / 'Movies') / '숏폼 편집'


def fill_gaps(caps, maxgap=1.0):
    """자막 사이 짧은 빈틈은 앞 자막을 늘려서 깜빡임을 없앤다."""
    out = [list(c) for c in caps]
    for i in range(len(out) - 1):
        if 0 < out[i + 1][0] - out[i][1] <= maxgap:
            out[i][1] = out[i + 1][0]
    return [tuple(c) for c in out]


def process(src, script_text, out, o):
    sents = script_sentences(script_text)
    info = probe(src)
    log(f'원본: {src.name} · {info["w"]}×{info["h"]} · {info["dur"]:.1f}초' + (f' · 대본 {len(sents)}문장' if sents else ''))
    T0 = time.time()
    with tempfile.TemporaryDirectory() as td:
        wav = Path(td) / 'a.wav'
        run([FFMPEG, '-y', '-v', 'error', '-i', str(src), '-vn', '-ac', '1', '-ar', '16000', str(wav)])
        log('말소리 인식 중…')
        res = transcribe(wav, script_text)
        segs = sentence_units([s for s in res['segments'] if norm(s['text'])])
        if not segs:
            raise SystemExit('말소리를 찾지 못했어요.')
        dropped = []
        if not o.keep_retakes:
            segs, dropped = drop_retakes(segs)
        match_script(segs, sents)
        ranges = speech_ranges(segs, o.keep_fillers, o.gap, o.pad, info['dur'])
        if not ranges:
            raise SystemExit('남길 말소리 구간이 없어요.')
        kept = sum(b - a for a, b in ranges)
        out.parent.mkdir(parents=True, exist_ok=True)
        rep = [f'원본 {info["dur"]:.1f}초 → 편집본 {kept:.1f}초 ({len(ranges)}조각)', '']
        if dropped:
            rep.append('NG로 보고 뺀 문장:')
            rep += [f'  {s["start"]:6.1f}s  {s["text"].strip()}' for s in dropped]
            rep.append('')
        rep.append('남긴 문장:')
        rep += [f'  {s["start"]:6.1f}s  {s["text"].strip()}' for s in segs]
        log('\n'.join(rep))
        if o.dry_run:
            return
        caps = [] if o.no_captions else fill_gaps(caption_lines(segs, sents, ranges, o.cap_len))
        sel = '+'.join(f'between(t,{a:.3f},{b:.3f})' for a, b in ranges)
        vf = (f"fps=30,select='{sel}',setpts=N/30/TB,"
              f"scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,setsar=1")
        if caps:
            ass = Path(td) / 'cap.ass'
            write_ass(caps, ass, o.cap_size, o.cap_pos)
            vf += f",subtitles={ass}:fontsdir=/System/Library/Fonts"
            with open(out.with_suffix('.srt'), 'w', encoding='utf-8') as f:
                for i, (a, b, t) in enumerate(caps, 1):
                    f.write(f'{i}\n{ts_srt(a)} --> {ts_srt(b)}\n{t}\n\n')
        af = f"aselect='{sel}',asetpts=N/SR/TB,loudnorm=I=-14:TP=-1.5:LRA=11,aresample=48000"
        log('편집본 만드는 중…')
        tmp = out.with_name('.' + out.stem + '.part.mp4')
        # 주의: 이 ffmpeg 9.1 빌드는 -movflags +faststart, 내장 aac + -b:a 조합에서 멈춘다
        run([FFMPEG, '-y', '-v', 'error', '-i', str(src), '-vf', vf, '-af', af,
             '-c:v', 'libx264', '-preset', 'medium', '-crf', '19', '-pix_fmt', 'yuv420p',
             '-c:a', 'aac_at', '-b:a', '192k', str(tmp)])
        tmp.replace(out)
        out.with_suffix('.txt').write_text('\n'.join(rep) + '\n', encoding='utf-8')
    log(f'완료 ({time.time() - T0:.0f}초): {out}')


def watch_once(o):
    """'넣기' 폴더의 새 영상을 편집해 '완성'에 넣고, 원본은 '원본'으로 옮긴다."""
    inbox, done, orig, fail = (WATCH_ROOT / n for n in ('넣기', '완성', '원본', '실패'))
    for d in (inbox, done, orig, fail):
        d.mkdir(parents=True, exist_ok=True)
    lock = WATCH_ROOT / '.편집중'
    if lock.exists() and time.time() - lock.stat().st_mtime < 3600:
        return
    for ph in inbox.glob('.*.icloud'):
        subprocess.run(['brctl', 'download', str(ph)], capture_output=True)
    vids = sorted((p for p in inbox.iterdir() if p.suffix.lower() in VIDEO_EXT and not p.name.startswith('.')),
                  key=lambda p: p.stat().st_mtime)
    for src in vids:
        st = src.stat()
        if time.time() - st.st_mtime < 20:
            continue
        time.sleep(3)
        if src.stat().st_size != st.st_size:
            continue
        lock.write_text(src.name)
        txt = src.with_suffix('.txt')
        script = txt.read_text(encoding='utf-8') if txt.exists() else ''
        out = done / f'{src.stem}_편집.mp4'
        log(time.strftime('[%Y-%m-%d %H:%M:%S] ') + f'편집 시작: {src.name}')
        try:
            process(src, script, out, o)
            dest = orig
        except BaseException as e:
            log(f'실패: {e}')
            (fail / f'{src.stem}_실패이유.txt').write_text(str(e) + '\n', encoding='utf-8')
            dest = fail
            if isinstance(e, KeyboardInterrupt):
                raise
        finally:
            lock.unlink(missing_ok=True)
        src.replace(dest / src.name)
        if txt.exists():
            txt.replace(dest / txt.name)


def main():
    ap = argparse.ArgumentParser(description='숏폼 자동 편집')
    ap.add_argument('video', nargs='?', help='영상 파일 (없으면 ~/Downloads 의 가장 최근 영상)')
    ap.add_argument('--script', help='대본 텍스트 파일 또는 대본 문장 자체')
    ap.add_argument('--out', help='결과 파일 경로')
    ap.add_argument('--watch', action='store_true', help='"숏폼 편집/넣기" 폴더의 새 영상을 한 번 훑어서 편집 (자동 실행용)')
    ap.add_argument('--no-captions', action='store_true', help='자막 넣지 않기')
    ap.add_argument('--keep-fillers', action='store_true', help='"어", "음" 같은 군말 남기기')
    ap.add_argument('--keep-retakes', action='store_true', help='다시 말한 앞부분(NG) 남기기')
    ap.add_argument('--gap', type=float, default=0.35, help='이보다 긴 쉼은 자름 (초, 기본 0.35)')
    ap.add_argument('--pad', type=float, default=0.12, help='말 앞뒤로 남길 여유 (초, 기본 0.12)')
    ap.add_argument('--cap-size', type=int, default=76, help='자막 글자 크기 (기본 76)')
    ap.add_argument('--cap-pos', type=float, default=0.68, help='자막 위치, 화면 위에서부터 비율 (기본 0.68)')
    ap.add_argument('--cap-len', type=int, default=14, help='자막 한 줄 최대 글자 수 (기본 14)')
    ap.add_argument('--dry-run', action='store_true', help='편집 계획만 보여주고 영상은 만들지 않기')
    o = ap.parse_args()
    if o.watch:
        return watch_once(o)
    src = Path(o.video).expanduser() if o.video else newest_video('~/Downloads')
    if not src.exists():
        sys.exit(f'파일이 없어요: {src}')
    script_text = ''
    if o.script:
        p = Path(o.script).expanduser()
        script_text = p.read_text(encoding='utf-8') if p.exists() else o.script
    out = Path(o.out).expanduser() if o.out else OUT_DIR / f'{src.stem}_편집.mp4'
    process(src, script_text, out, o)


if __name__ == '__main__':
    main()
