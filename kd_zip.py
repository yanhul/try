"""Bounded, validating DOCX (ZIP) reader shared by every kiem dem stage.

Never extracts to the filesystem. Every entry (XML and media) is streamed in chunks with
its CRC verified by zipfile; declared sizes AND actually streamed bytes are bounded.

Limits are ON by default. The default values are PROVISIONAL staging limits (Dot review
2026-12-29) and must be re-confirmed from the metadata distribution of the 64 real DOCX
before they are treated as production values. Override with positive integers:
  KD_MAX_XML_BYTES    per XML/.rels entry, expanded          (default 32 MiB)
  KD_MAX_DOCX_BYTES   compressed .docx / download size        (default 64 MiB)
  KD_MAX_TOTAL_BYTES  sum of all expanded entries             (default 256 MiB)
  KD_MAX_ENTRIES      number of entries in the archive        (default 4096)
Memory is bounded by these caps (only the wanted XML parts are kept); work is linear in
the bounded byte count, and each archive is decompressed exactly once per stage.
"""
import io
import os
import zipfile
import zlib

MiB = 1024 * 1024
DEFAULTS = {'xml_entry': 32 * MiB, 'docx': 64 * MiB, 'total': 256 * MiB, 'entries': 4096}
ENV = {'xml_entry': 'KD_MAX_XML_BYTES', 'docx': 'KD_MAX_DOCX_BYTES', 'total': 'KD_MAX_TOTAL_BYTES', 'entries': 'KD_MAX_ENTRIES'}
WANTED = ('word/document.xml', 'word/comments.xml', 'word/styles.xml')
CHUNK = 1 << 20


class DocxError(ValueError):
    pass


def limits(env=None):
    env = os.environ if env is None else env
    out = {}
    for key, var in ENV.items():
        raw = env.get(var)
        if raw is None or raw.strip() == '':
            out[key] = DEFAULTS[key]
            continue
        if not raw.strip().isdigit() or int(raw) <= 0:
            raise DocxError(f'{var}={raw!r}: phải là số nguyên dương')
        out[key] = int(raw)
    return out


def _is_xml(name):
    return name.lower().endswith(('.xml', '.rels'))


def _precheck_eocd(data, lim):
    """Doc End-Of-Central-Directory TRUOC khi zipfile cap phat: gioi han so entry va kich thuoc central dir."""
    tail = data[-(22 + 65535):]
    i = tail.rfind(b'PK\x05\x06')
    if i < 0 or len(tail) - i < 22:
        raise DocxError('ZIP hỏng: không có End of Central Directory')
    eocd = tail[i:i + 22]
    n_disk, n_total = int.from_bytes(eocd[8:10], 'little'), int.from_bytes(eocd[10:12], 'little')
    cd_size, cd_off = int.from_bytes(eocd[12:16], 'little'), int.from_bytes(eocd[16:20], 'little')
    if 0xFFFF in (n_disk, n_total) or 0xFFFFFFFF in (cd_size, cd_off):
        raise DocxError('ZIP64 không được hỗ trợ cho DOCX (vượt giới hạn entries/kích thước)')
    if max(n_disk, n_total) > lim['entries']:
        raise DocxError(f'{max(n_disk, n_total)} entries (central directory) > giới hạn entries {lim["entries"]}')
    if cd_size > len(data) or cd_off + cd_size > len(data):
        raise DocxError('ZIP hỏng: central directory vượt kích thước file')


def read_docx(data, want=WANTED, limits=None):
    """Validate the whole archive and return {name: bytes} for the wanted parts present."""
    lim = globals()['limits']() if limits is None else limits
    if not isinstance(data, (bytes, bytearray)):
        raise DocxError('read_docx cần bytes (một snapshot duy nhất)')
    if len(data) > lim['docx']:
        raise DocxError(f'DOCX {len(data)} byte > giới hạn docx {lim["docx"]}')
    _precheck_eocd(bytes(data), lim)
    try:
        zf = zipfile.ZipFile(io.BytesIO(bytes(data)))
        infos = zf.infolist()
    except (zipfile.BadZipFile, zipfile.LargeZipFile, OSError, ValueError, EOFError, NotImplementedError) as e:
        raise DocxError(f'ZIP hỏng: {e}') from e
    if len(infos) > lim['entries']:
        raise DocxError(f'{len(infos)} entries > giới hạn entries {lim["entries"]}')
    names = [i.filename for i in infos]
    if len(set(names)) != len(names):
        dup = sorted({n for n in names if names.count(n) > 1})
        raise DocxError(f'tên entry trùng (duplicate): {dup[:5]}')
    if 'word/document.xml' not in names:
        raise DocxError('thiếu word/document.xml')
    declared = 0
    for i in infos:
        if i.flag_bits & 0x1:
            raise DocxError(f'{i.filename}: entry được mã hoá (encrypted)')
        if i.file_size < 0 or i.compress_size < 0:
            raise DocxError(f'{i.filename}: metadata không hợp lệ')
        if _is_xml(i.filename) and i.file_size > lim['xml_entry']:
            raise DocxError(f'{i.filename}: XML khai báo {i.file_size} byte > giới hạn {lim["xml_entry"]}')
        declared += i.file_size
        if declared > lim['total']:
            raise DocxError(f'tổng khai báo > giới hạn total {lim["total"]}')
    out, total = {}, 0
    for i in infos:
        cap = lim['xml_entry'] if _is_xml(i.filename) else lim['total']
        keep = i.filename in want
        buf, n = [], 0
        try:
            with zf.open(i) as fh:
                while True:
                    chunk = fh.read(CHUNK)          # CRC is verified by zipfile when the stream ends
                    if not chunk:
                        break
                    n += len(chunk); total += len(chunk)
                    if n > cap:
                        raise DocxError(f'{i.filename}: luồng thực > giới hạn {cap}')
                    if total > lim['total']:
                        raise DocxError(f'tổng giải nén thực > giới hạn total {lim["total"]}')
                    if keep:
                        buf.append(chunk)
        except DocxError:
            raise
        except (zipfile.BadZipFile, OSError, ValueError, EOFError, NotImplementedError, RuntimeError, zlib.error) as e:
            raise DocxError(f'{i.filename}: {e}') from e
        if n != i.file_size:
            raise DocxError(f'{i.filename}: luồng thực {n} byte ≠ khai báo {i.file_size}')
        if keep:
            out[i.filename] = b''.join(buf)
    return out
