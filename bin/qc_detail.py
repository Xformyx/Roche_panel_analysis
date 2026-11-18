#!/usr/bin/env python3
"""Reconstruct the first-pass alignment ledger for one order.

The published BAM keeps proper pairs only, so unmapped and improper reads are
not on disk. This job trims the original FASTQ the same way the pipeline did
(subsample, UMI cut, fastp) and streams a new BWA alignment into the dbg_*
metrics. Kraken2, T2T, UniVec and RepeatMasker tracks are not installed, so
those classes stay in the residual buckets and are labeled as such.
"""

import array
import json
import math
import os
import shlex
import signal
import subprocess
import sys
import time
import zlib

SCHEMA_VERSION = "1"
ADAPTERS = ("AGATCGGAAGAGC", "CTGTCTCTTATACACATCT")
PRIMARY = {f"chr{i}" for i in range(1, 23)} | {str(i) for i in range(1, 23)} | {"chrX", "chrY", "X", "Y"}
UNMAPPED_SAMPLE_MAX = 200_000
MAPPED_SAMPLE_MAX = 200_000


def _now():
    return time.strftime("%Y-%m-%dT%H:%M:%S")


class JobLog:
    def __init__(self, out_dir):
        self.out_dir = out_dir
        self.path = os.path.join(out_dir, "qc_detail.log")
        self.status_path = os.path.join(out_dir, "status.json")
        self._last = 0.0

    def write(self, message):
        line = f"[{_now()}] {message}\n"
        with open(self.path, "a", encoding="utf-8") as handle:
            handle.write(line)
        print(line, end="", flush=True)

    def status(self, status, progress, message):
        now = time.time()
        if status == "running" and progress not in (0, 100) and now - self._last < 1.5:
            return
        self._last = now
        payload = {"status": status, "progress": int(progress), "message": message, "updated_at": _now()}
        tmp = self.status_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(payload, handle)
        os.replace(tmp, self.status_path)


def parse_umi_trim(structure):
    """Return template-leading bases to drop for a structure like '3M3S+T'."""
    head = str(structure or "").split()
    token = head[0] if head else ""
    total = 0
    number = ""
    for char in token:
        if char.isdigit():
            number += char
            continue
        if char in "MS" and number:
            total += int(number)
        number = ""
        if char in "+-":
            break
    return total


def load_bed(path):
    intervals = {}
    if not path or not os.path.isfile(path):
        return intervals
    opener = gzip.open if path.endswith(".gz") else open
    with opener(path, "rt", errors="replace") as handle:
        for line in handle:
            if not line.strip() or line.startswith(("#", "track", "browser", "@")):
                continue
            parts = line.rstrip("\n").split("\t")
            if len(parts) < 3:
                parts = line.split()
            if len(parts) < 3:
                continue
            try:
                start, end = int(parts[1]), int(parts[2])
            except ValueError:
                continue
            intervals.setdefault(parts[0], []).append((start, end))
    for chrom, rows in intervals.items():
        rows.sort()
        merged = []
        for start, end in rows:
            if merged and start <= merged[-1][1]:
                merged[-1] = (merged[-1][0], max(merged[-1][1], end))
            else:
                merged.append((start, end))
        intervals[chrom] = merged
    return intervals


def _overlaps(intervals, chrom, start, end):
    rows = intervals.get(chrom) or []
    lo, hi = 0, len(rows)
    while lo < hi:
        mid = (lo + hi) // 2
        if rows[mid][1] <= start:
            lo = mid + 1
        else:
            hi = mid
    return lo < len(rows) and rows[lo][0] < end


def _distance(intervals, chrom, start, end):
    rows = intervals.get(chrom) or []
    if not rows:
        return None
    if _overlaps(intervals, chrom, start, end):
        return 0
    lo, hi = 0, len(rows)
    while lo < hi:
        mid = (lo + hi) // 2
        if rows[mid][1] <= start:
            lo = mid + 1
        else:
            hi = mid
    best = None
    for index in (lo - 1, lo):
        if 0 <= index < len(rows):
            iv_start, iv_end = rows[index]
            gap = iv_start - end if end <= iv_start else start - iv_end
            gap = max(0, gap)
            best = gap if best is None else min(best, gap)
    return best


def ref_length(cigartuples):
    total = 0
    for op, length in cigartuples or []:
        if op in (0, 2, 3, 7, 8):
            total += length
    return total


def softclip_lengths(cigartuples, reverse):
    """Return (total S, 3' S)."""
    clips = [(index, length) for index, (op, length) in enumerate(cigartuples or []) if op == 4]
    total = sum(length for _, length in clips)
    if not cigartuples:
        return 0, 0
    three = 0
    if reverse:
        if cigartuples[0][0] == 4:
            three = cigartuples[0][1]
    elif cigartuples[-1][0] == 4:
        three = cigartuples[-1][1]
    return total, three


def indel_bases(cigartuples):
    inserted = deleted = 0
    for op, length in cigartuples or []:
        if op == 1:
            inserted += length
        elif op == 2:
            deleted += length
    return inserted, deleted


def aligned_matches(cigartuples):
    return sum(length for op, length in cigartuples or [] if op in (0, 7, 8))


def _mean_phred(qualities):
    if not qualities:
        return 0.0
    acc = 0.0
    for value in qualities:
        acc += 10 ** (-value / 10)
    mean = acc / len(qualities)
    if mean <= 0:
        return 60.0
    return max(0.0, -10 * math.log10(mean))


def _entropy(seq):
    if len(seq) < 3:
        return 0.0
    counts = {}
    for index in range(len(seq) - 2):
        kmer = seq[index:index + 3]
        counts[kmer] = counts.get(kmer, 0) + 1
    total = sum(counts.values())
    entropy = 0.0
    for count in counts.values():
        prob = count / total
        entropy -= prob * math.log2(prob)
    return entropy / 6


def _adapter_fraction(seq):
    if not seq:
        return 0.0
    covered = 0
    for adapter in ADAPTERS:
        motif = adapter[:12]
        for offset in range(0, max(1, len(seq) - 11)):
            window = seq[offset:offset + 12]
            if len(window) < 12:
                break
            mismatches = sum(a != b for a, b in zip(window, motif))
            if mismatches <= 1:
                covered += 12
                break
    return min(1.0, covered / len(seq))


def classify_unmapped(seq, qualities):
    """U1, U2, then quality residual. External reference classes are not run."""
    seq = (seq or "").upper()
    length = len(seq) or 1
    g_count = seq.count("G")
    longest_g = longest_same = run = 1
    prev = ""
    for base in seq:
        if base == prev:
            run += 1
        else:
            run = 1
            prev = base
        longest_same = max(longest_same, run)
        if base == "G":
            longest_g = max(longest_g, run)
    low_complex = (
        g_count / length >= 0.8
        or longest_g >= 0.5 * length
        or _entropy(seq) < 0.5
        or longest_same / length >= 0.5
    )
    if low_complex:
        return "UNM_LOWCOMPLEX"
    if _adapter_fraction(seq) >= 0.2:
        return "UNM_ADAPTER"
    if _mean_phred(qualities) < 20:
        return "UNM_UNCLASS_LOWQ"
    return "UNM_UNCLASS_HIGHQ"


def pair_bucket(flag):
    unmapped = bool(flag & 0x4)
    mate_unmapped = bool(flag & 0x8)
    proper = bool(flag & 0x2)
    if proper:
        return "P1"
    if not unmapped and not mate_unmapped:
        return "P2"
    if not unmapped and mate_unmapped:
        return "P3"
    if unmapped and not mate_unmapped:
        return "P4"
    return "P5"


def wilson(successes, total):
    if total <= 0:
        return 0.0, 0.0
    z = 1.96
    p = successes / total
    denom = 1 + z * z / total
    center = (p + z * z / (2 * total)) / denom
    margin = z * math.sqrt(p * (1 - p) / total + z * z / (4 * total * total)) / denom
    return max(0.0, center - margin), min(1.0, center + margin)


def _quantile(values, q):
    if not values:
        return 0
    ordered = sorted(values)
    pos = (len(ordered) - 1) * q
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    if lo == hi:
        return ordered[lo]
    return ordered[lo] * (hi - pos) + ordered[hi] * (pos - lo)


def fastp_parts(fastp_json):
    summary = fastp_json.get("summary") or {}
    before = (summary.get("before_filtering") or {}).get("total_reads") or 0
    after = (summary.get("after_filtering") or {}).get("total_reads") or 0
    filtering = fastp_json.get("filtering_result") or {}
    reasons = [
        ("low quality", int(filtering.get("low_quality_reads") or 0)),
        ("too many N", int(filtering.get("too_many_N_reads") or 0)),
        ("too short", int(filtering.get("too_short_reads") or 0)),
        ("too long", int(filtering.get("too_long_reads") or 0)),
        ("low complexity", int(filtering.get("low_complexity_reads") or 0)),
    ]
    return int(before), int(after), reasons


class Accumulator:
    def __init__(self, bed, r3=0):
        self.bed = bed
        self.r3 = r3
        self.primary = 0
        self.buckets = {key: 0 for key in ("P1", "P2", "P3", "P4", "P5")}
        self.mapped = 0
        self.r1_total = self.r1_mapped = 0
        self.r2_total = self.r2_mapped = 0
        self.on = 0
        self.off = {key: 0 for key in (
            "OFF_MATE_ON", "OFF_NEAR_250", "OFF_NEAR_1000", "OFF_CHIMERA_ON",
            "OFF_MT", "OFF_NONPRIMARY_CONTIG", "OFF_UNANNOTATED",
        )}
        self.improper = {"I1": 0, "I2": 0, "I3": 0, "I4": 0}
        self._pending_fr = []
        self._p1_tlen = array.array("I")
        self._insert_sampled = False
        self.mapq0 = self.mapq_lt20 = self.mapq_ge60 = 0
        self.xa = self.sa = 0
        self.soft_bases = self.read_bases = self.soft3 = 0
        self.soft20 = self.soft50 = 0
        self.nm = self.match_bases = self.indel = 0
        self.feature_n = 0
        self.unmapped_n = 0
        self.unmapped_sample = 0
        self.unmapped_class = {}
        self._seen = {}

    def add(self, read):
        if read.is_secondary or read.is_supplementary:
            return
        self.primary += 1
        bucket = pair_bucket(read.flag)
        self.buckets[bucket] += 1
        if read.is_read1:
            self.r1_total += 1
            if not read.is_unmapped:
                self.r1_mapped += 1
        elif read.is_read2:
            self.r2_total += 1
            if not read.is_unmapped:
                self.r2_mapped += 1
        if not read.is_unmapped:
            self.mapped += 1
            self._mapped_features(read)
        else:
            self._unmapped(read)
        mate = self._seen.pop(read.query_name, None)
        if mate is None:
            self._seen[read.query_name] = read
            return
        self._pair(mate, read)

    def _keep(self, name, taken, cap):
        if taken >= cap:
            return False
        step = max(1, int((self.r3 or cap) / cap))
        return zlib.adler32(str(name).encode()) % step == 0

    def _mapped_features(self, read):
        if not self._keep(read.query_name, self.feature_n, MAPPED_SAMPLE_MAX):
            return
        self.feature_n += 1
        mapq = read.mapping_quality or 0
        if mapq == 0:
            self.mapq0 += 1
        if mapq < 20:
            self.mapq_lt20 += 1
        if mapq >= 60:
            self.mapq_ge60 += 1
        if read.has_tag("XA"):
            self.xa += 1
        if read.has_tag("SA"):
            self.sa += 1
        clip, clip3 = softclip_lengths(read.cigartuples, read.is_reverse)
        qlen = len(read.query_sequence or "")
        self.soft_bases += clip
        self.soft3 += clip3
        self.read_bases += qlen
        if qlen and clip >= 0.2 * qlen:
            self.soft20 += 1
        if qlen and clip >= 0.5 * qlen:
            self.soft50 += 1
        matches = aligned_matches(read.cigartuples)
        self.match_bases += matches
        if read.has_tag("NM"):
            self.nm += int(read.get_tag("NM") or 0)
        inserted, deleted = indel_bases(read.cigartuples)
        self.indel += inserted + deleted

    def _unmapped(self, read):
        self.unmapped_n += 1
        if not self._keep(read.query_name, self.unmapped_sample, UNMAPPED_SAMPLE_MAX):
            return
        qualities = list(read.query_qualities or [])
        label = classify_unmapped(read.query_sequence or "", qualities)
        self.unmapped_class[label] = self.unmapped_class.get(label, 0) + 1
        self.unmapped_sample += 1

    def _read_span(self, read):
        if read.is_unmapped or not read.reference_name:
            return None
        start = int(read.reference_start or 0)
        length = ref_length(read.cigartuples) or len(read.query_sequence or "")
        return read.reference_name, start, start + max(1, length)

    def _on(self, read):
        span = self._read_span(read)
        if not span or not self.bed:
            return False
        return _overlaps(self.bed, *span)

    def _off_class(self, read, mate_on):
        if mate_on:
            return "OFF_MATE_ON"
        span = self._read_span(read)
        chrom = read.reference_name or ""
        dist = _distance(self.bed, *span) if span and self.bed else None
        if dist is not None and dist <= 250:
            return "OFF_NEAR_250"
        if dist is not None and dist <= 1000:
            return "OFF_NEAR_1000"
        if read.has_tag("SA") and self._sa_hits_capture(read.get_tag("SA")):
            return "OFF_CHIMERA_ON"
        if chrom in ("chrM", "MT", "chrMT", "M"):
            return "OFF_MT"
        if chrom and chrom not in PRIMARY:
            return "OFF_NONPRIMARY_CONTIG"
        return "OFF_UNANNOTATED"

    def _sa_hits_capture(self, sa):
        if not sa or not self.bed:
            return False
        for part in str(sa).split(";"):
            fields = part.split(",")
            if len(fields) < 4:
                continue
            try:
                pos = int(fields[1]) - 1
            except ValueError:
                continue
            if _overlaps(self.bed, fields[0], pos, pos + 1):
                return True
        return False

    def _pair(self, left, right):
        on_left = self._on(left)
        on_right = self._on(right)
        for read, own, mate in ((left, on_left, on_right), (right, on_right, on_left)):
            if read.is_unmapped:
                continue
            if own:
                self.on += 1
            else:
                self.off[self._off_class(read, mate)] += 1
        if left.is_read1 and left.is_proper_pair and not left.is_unmapped:
            tlen = abs(int(left.template_length or 0))
            if len(self._p1_tlen) < 8_000_000:
                self._p1_tlen.append(tlen)
            else:
                self._insert_sampled = True
        for read in (left, right):
            if pair_bucket(read.flag) == "P2":
                self._improper(read)

    def _improper(self, read):
        mate = read.next_reference_name
        if mate not in ("=", read.reference_name) and mate not in (None, "*"):
            self.improper["I1"] += 1
            return
        # FR is forward read1 + reverse read2, or the reverse of that pair.
        reverse = read.is_reverse
        mate_reverse = bool(read.flag & 0x20)
        fr = reverse != mate_reverse
        if not fr:
            self.improper["I2"] += 1
            return
        self._pending_fr.append(abs(int(read.template_length or 0)))

    def finish(self):
        for read in list(self._seen.values()):
            if read.is_unmapped:
                continue
            if self._on(read):
                self.on += 1
            else:
                self.off[self._off_class(read, False)] += 1
        self._seen.clear()
        if self._p1_tlen:
            q3 = _quantile(self._p1_tlen, 0.75)
            q1 = _quantile(self._p1_tlen, 0.25)
            cutoff = q3 + 3 * (q3 - q1)
        else:
            cutoff = 10**9
        for tlen in self._pending_fr:
            if tlen > cutoff:
                self.improper["I3"] += 1
            else:
                self.improper["I4"] += 1
        self._pending_fr = []


def _pct(num, den):
    if not den:
        return None
    return round(100.0 * num / den, 4)


def build_report(acc, r3, r4, stored_aligned, stored_rate):
    p1 = acc.buckets["P1"]
    r5 = acc.primary
    r6 = acc.mapped
    r7 = p1
    reasons_sum = 0
    ledger = []
    lost = max(0, r3 - r4)
    # reasons are filled by caller via attributes
    for name, count in acc.fastp_reasons:
        reasons_sum += count
        ledger.append({"stage": f"fastp {name}", "reads": count, "pct_of_R3": _pct(count, r3)})
    mate = lost - reasons_sum
    ledger.append({"stage": "fastp mate loss", "reads": mate, "pct_of_R3": _pct(mate, r3)})
    labels = {
        "P1": "proper pair", "P2": "improper pair", "P3": "mapped, mate unmapped",
        "P4": "unmapped, mate mapped", "P5": "both unmapped",
    }
    pair_sum = 0
    for key in ("P1", "P2", "P3", "P4", "P5"):
        pair_sum += acc.buckets[key]
        ledger.append({
            "stage": labels[key], "reads": acc.buckets[key], "pct_of_R3": _pct(acc.buckets[key], r3),
        })
    closure = (reasons_sum + mate + pair_sum) - r3
    checks = [
        {"check": "C1", "lhs": r4, "rhs": r5, "diff": r4 - r5, "pass": r4 == r5,
         "detail": "fastp 출력과 BWA primary 수"},
        {"check": "C4", "lhs": reasons_sum + mate + pair_sum, "rhs": r3, "diff": closure,
         "pass": abs(closure) <= 1, "detail": "fastp 탈락과 pair 상태의 합이 R3와 같은지"},
    ]
    if stored_aligned is not None:
        checks.append({
            "check": "C2", "lhs": r7, "rhs": stored_aligned, "diff": r7 - stored_aligned,
            "pass": r7 == stored_aligned,
            "detail": "재정렬 proper 수와 저장된 Picard PF_READS_ALIGNED. UMI consensus BAM이면 다를 수 있습니다.",
        })
    off_n = sum(acc.off.values())
    unmapped_rows = []
    for label, count in sorted(acc.unmapped_class.items()):
        lo, hi = wilson(count, acc.unmapped_sample or 1)
        est = round(count / acc.unmapped_sample * acc.unmapped_n) if acc.unmapped_sample else 0
        unmapped_rows.append({
            "class": label,
            "sample_reads": count,
            "pct_of_unmapped": _pct(count, acc.unmapped_sample),
            "est_reads": est,
            "pct_of_R3": _pct(est, r3),
            "ci_lo": round(100 * lo, 3),
            "ci_hi": round(100 * hi, 3),
        })
    off_rows = []
    for label, count in acc.off.items():
        if not count:
            continue
        off_rows.append({
            "class": label, "n": count,
            "pct_of_off": _pct(count, off_n),
            "pct_of_R3": _pct(count, r3),
            "pct_of_mapped": _pct(count, r6),
        })
    feat_den = acc.feature_n or 1
    p2 = acc.buckets["P2"] or 1
    return {
        "schema_version": SCHEMA_VERSION,
        "counts": {
            "R3": r3, "R4": r4, "R5": r5, "R6": r6, "R7": r7,
            **acc.buckets, "on": acc.on, "off": off_n,
        },
        "checks": checks,
        "ledger": ledger,
        "closure_err": closure,
        "mapping": {
            "dbg_aln_proper": _pct(p1, r3),
            "dbg_mapped_of_R4": _pct(r6, r5),
            "dbg_mapped_of_R3": _pct(r6, r3),
            "dbg_proper_of_mapped": _pct(p1, r6),
            "r1_mapping_rate": _pct(acc.r1_mapped, acc.r1_total),
            "r2_mapping_rate": _pct(acc.r2_mapped, acc.r2_total),
            "dbg_mate_gap": None if not acc.r1_total or not acc.r2_total else round(abs(
                (100.0 * acc.r1_mapped / acc.r1_total) - (100.0 * acc.r2_mapped / acc.r2_total)
            ), 4),
            "stored_alignment_rate": stored_rate,
        },
        "improper": [
            {"code": key, "n": acc.improper[key], "pct_of_P2": _pct(acc.improper[key], acc.buckets["P2"]),
             "pct_of_R3": _pct(acc.improper[key], r3)}
            for key in ("I1", "I2", "I3", "I4") if acc.improper[key]
        ],
        "mapped_features": {
            "sampled_reads": acc.feature_n,
            "mapq0_pct": _pct(acc.mapq0, feat_den),
            "mapq_lt20_pct": _pct(acc.mapq_lt20, feat_den),
            "mapq_ge60_pct": _pct(acc.mapq_ge60, feat_den),
            "xa_pct": _pct(acc.xa, feat_den),
            "sa_pct": _pct(acc.sa, feat_den),
            "softclip_base_pct": _pct(acc.soft_bases, acc.read_bases),
            "softclip_3p_share_pct": _pct(acc.soft3, acc.soft_bases),
            "softclip_ge20_pct": _pct(acc.soft20, feat_den),
            "softclip_ge50_pct": _pct(acc.soft50, feat_den),
            "nm_per_aligned_base": round(acc.nm / acc.match_bases, 6) if acc.match_bases else None,
            "indel_per_aligned_base": round(acc.indel / acc.match_bases, 6) if acc.match_bases else None,
        },
        "unmapped": unmapped_rows,
        "offtarget": off_rows,
        "on_target": {
            "reads": acc.on,
            "pct_of_R3": _pct(acc.on, r3),
            "pct_of_mapped": _pct(acc.on, r6),
        },
        "notes": [
            "이 값은 원본 FASTQ를 같은 subsample·UMI 절단·fastp 조건으로 다시 정렬한 1차 BWA 결과입니다.",
            "화면의 Alignment Rate는 저장된 최종 BAM 기준이라, UMI consensus 이후 값과 다를 수 있습니다.",
            "PhiX, T2T, Kraken2, UniVec, RepeatMasker 주석이 없어 해당 클래스는 분리하지 않았습니다. 남은 unmapped는 저품질/고품질 미분류이고, capture 주변이 아닌 off-target은 OFF_UNANNOTATED입니다.",
            "정상 샘플 기준이 20개 미만이라 가설 판정은 판단 보류입니다.",
        ],
        "verdicts": [
            {"id": "H0", "hypothesis": "집계가 R3 기준으로 닫히는지",
             "judgement": "근거 있음" if any(not item["pass"] for item in checks if item["check"] in ("C1", "C4")) else "판단 보류",
             "reason": "C1 또는 C4가 실패하면 재정렬 집계를 먼저 확인합니다. 기준 샘플이 없어 그 외 가설은 판정하지 않습니다."},
        ],
        "limitations": {
            "external_databases": ["PhiX", "T2T-CHM13", "Kraken2", "UniVec", "RepeatMasker", "GENCODE exon track"],
            "insert_distribution_sampled": acc._insert_sampled,
            "unmapped_sampled": acc.unmapped_sample < acc.unmapped_n,
            "unmapped_sample_size": acc.unmapped_sample,
        },
    }


def _run(cmd, log, cwd):
    log.write(" ".join(cmd))
    result = subprocess.run(cmd, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    if result.stdout:
        log.write(result.stdout[-4000:])
    if result.returncode != 0:
        raise RuntimeError(f"command failed ({result.returncode}): {' '.join(cmd[:6])}")
    return result


def _prepare_fastq(job, log):
    work = os.path.join(job["out_dir"], "tmp")
    os.makedirs(work, exist_ok=True)
    r1, r2 = job["r1"], job["r2"]
    threads = str(job.get("threads") or 4)
    if job.get("subsample"):
        log.status("running", 8, "seqtk subsample")
        seed = str(job.get("seqtk_seed") or 12345)
        size = str(job.get("seqtk_sample_size") or 40000000)
        s1, s2 = os.path.join(work, "sub_R1.fastq.gz"), os.path.join(work, "sub_R2.fastq.gz")
        _run(["bash", "-lc", f"seqtk sample -s {seed} '{r1}' {size} | gzip -1 > '{s1}'"], log, work)
        _run(["bash", "-lc", f"seqtk sample -s {seed} '{r2}' {size} | gzip -1 > '{s2}'"], log, work)
        r1, r2 = s1, s2
    trim = int(job.get("umi_trim") or 0)
    if trim > 0:
        log.status("running", 18, f"UMI {trim}bp 절단")
        t1, t2 = os.path.join(work, "umi_R1.fastq.gz"), os.path.join(work, "umi_R2.fastq.gz")
        _run(["bash", "-lc", f"seqtk trimfq -b {trim} '{r1}' | gzip -1 > '{t1}'"], log, work)
        _run(["bash", "-lc", f"seqtk trimfq -b {trim} '{r2}' | gzip -1 > '{t2}'"], log, work)
        r1, r2 = t1, t2
    log.status("running", 30, "fastp")
    o1, o2 = os.path.join(work, "trim_R1.fastq.gz"), os.path.join(work, "trim_R2.fastq.gz")
    fastp_json = os.path.join(work, "fastp.detail.json")
    options = shlex.split(job.get("fastp_options") or "-g -W 5 -q 20 -u 40 -x -3 -l 75 -c")
    html = os.path.join(work, "fastp.html")
    _run(["fastp", "-i", r1, "-o", o1, "-I", r2, "-O", o2,
          "--json", fastp_json, "--html", html, "-w", threads, *options], log, work)
    return o1, o2, fastp_json, work


def _consume_bwa(job, r1, r2, log, bed, r3):
    log.status("running", 45, "BWA 정렬과 ledger 계산")
    cmd = [
        "bwa", "mem", "-t", str(job.get("threads") or 4), "-Y",
        job["genome"], r1, r2,
    ]
    log.write(" ".join(cmd))
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    acc = Accumulator(bed, r3)
    deadline = time.time()

    def _drain_err():
        err_path = os.path.join(job["out_dir"], "bwa.stderr")
        with open(err_path, "ab") as handle:
            while True:
                chunk = proc.stderr.read(65536)
                if not chunk:
                    break
                handle.write(chunk)
    import threading
    thread = threading.Thread(target=_drain_err, daemon=True)
    thread.start()
    import pysam
    stream = pysam.AlignmentFile(proc.stdout, "r")
    for index, read in enumerate(stream, start=1):
        acc.add(read)
        if index % 1_000_000 == 0:
            frac = min(40, int(40 * acc.primary / r3)) if r3 else 10
            log.status("running", 45 + frac, f"정렬 read {acc.primary:,} 집계")
            log.write(f"counted {acc.primary:,} primary reads")
    stream.close()
    code = proc.wait()
    thread.join(timeout=5)
    if code != 0:
        raise RuntimeError(f"bwa mem exited {code}")
    acc.finish()
    return acc


def run_job(job):
    out = job["out_dir"]
    os.makedirs(out, exist_ok=True)
    log = JobLog(out)
    log.status("running", 1, "QC Detail 준비")
    log.write("QC Detail start")
    stored = {}
    if job.get("stored_fastp") and os.path.isfile(job["stored_fastp"]):
        with open(job["stored_fastp"], encoding="utf-8") as handle:
            stored = json.load(handle)
    stored_r3, _, _ = fastp_parts(stored) if stored else (0, 0, [])
    r1, r2, fastp_path, work = _prepare_fastq(job, log)
    with open(fastp_path, encoding="utf-8") as handle:
        fresh = json.load(handle)
    r3, r4, reasons = fastp_parts(fresh)
    if stored_r3 and stored_r3 != r3:
        log.write(f"재실행 fastp 입력 {r3:,}와 저장된 fastp 입력 {stored_r3:,}가 다릅니다. 저장된 분석과 조건이 다를 수 있습니다.")
    bed = load_bed(job.get("bed") or "")
    acc = _consume_bwa(job, r1, r2, log, bed, r3 or stored_r3 or r4 or 1)
    acc.fastp_reasons = reasons
    log.status("running", 92, "결과 정리")
    report = build_report(
        acc, r3, r4,
        job.get("stored_aligned_reads"),
        job.get("stored_alignment_rate"),
    )
    report["fastq"] = {"recomputed_R3": r3, "stored_R3": stored_r3, "R4": r4}
    report_path = os.path.join(out, "dbg_qc.json")
    with open(report_path, "w", encoding="utf-8") as handle:
        json.dump(report, handle, ensure_ascii=False, indent=2)
    _write_tsv(os.path.join(out, "ledger.tsv"), ["stage", "reads", "pct_of_R3"], report["ledger"])
    _write_tsv(os.path.join(out, "checks.tsv"), ["check", "lhs", "rhs", "diff", "pass", "detail"], report["checks"])
    _write_tsv(os.path.join(out, "unmapped_class.tsv"),
               ["class", "sample_reads", "pct_of_unmapped", "est_reads", "pct_of_R3", "ci_lo", "ci_hi"],
               report["unmapped"])
    _write_tsv(os.path.join(out, "offtarget_class.tsv"),
               ["class", "n", "pct_of_off", "pct_of_R3", "pct_of_mapped"],
               report["offtarget"])
    log.write("QC Detail completed")
    log.status("completed", 100, "QC Detail 완료")
    subprocess.run(["rm", "-rf", work], check=False)


def _write_tsv(path, columns, rows):
    with open(path, "w", encoding="utf-8") as handle:
        handle.write("\t".join(columns) + "\n")
        for row in rows:
            handle.write("\t".join("" if row.get(col) is None else str(row.get(col)) for col in columns) + "\n")


def main():
    if len(sys.argv) != 2:
        print("usage: qc_detail.py job.json", file=sys.stderr)
        return 2
    with open(sys.argv[1], encoding="utf-8") as handle:
        job = json.load(handle)
    log = JobLog(job["out_dir"])

    def _stop(signum, _frame):
        log.write(f"signal {signum}")
        log.status("cancelled", log_progress(job["out_dir"]), "QC Detail 중지")
        sys.exit(1)

    signal.signal(signal.SIGTERM, _stop)
    try:
        run_job(job)
    except Exception as exc:
        log.write(f"ERROR {exc}")
        log.status("failed", log_progress(job["out_dir"]), str(exc)[:400])
        return 1
    return 0


def log_progress(out_dir):
    path = os.path.join(out_dir, "status.json")
    try:
        with open(path, encoding="utf-8") as handle:
            return int(json.load(handle).get("progress") or 0)
    except (OSError, ValueError, json.JSONDecodeError):
        return 0


if __name__ == "__main__":
    sys.exit(main())
