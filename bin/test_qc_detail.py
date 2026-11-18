import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(__file__))
import qc_detail as qd


class Read:
    def __init__(self, qname, flag, ref="chr1", pos=100, mate_ref="=", mate_pos=200,
                 tlen=300, mapq=60, seq="ACGTACGTACGT", qual=None, cigar=None, tags=None):
        self.query_name = qname
        self.flag = flag
        self.reference_name = None if flag & 0x4 else ref
        self.reference_start = pos
        self.next_reference_name = mate_ref
        self.next_reference_start = mate_pos
        self.template_length = tlen
        self.mapping_quality = mapq
        self.query_sequence = seq
        self.query_qualities = qual if qual is not None else [30] * len(seq)
        self.cigartuples = cigar if cigar is not None else [(0, len(seq))]
        self._tags = tags or {}
        self.is_secondary = bool(flag & 0x100)
        self.is_supplementary = bool(flag & 0x800)
        self.is_unmapped = bool(flag & 0x4)
        self.is_proper_pair = bool(flag & 0x2)
        self.is_reverse = bool(flag & 0x10)
        self.is_read1 = bool(flag & 0x40)
        self.is_read2 = bool(flag & 0x80)
        self.mate_is_unmapped = bool(flag & 0x8)

    def has_tag(self, name):
        return name in self._tags

    def get_tag(self, name):
        return self._tags[name]


class QcDetailMathTest(unittest.TestCase):
    def test_umi_trim_and_unmapped_classes(self):
        self.assertEqual(qd.parse_umi_trim("3M3S+T 3M3S+T"), 6)
        low = "G" * 40
        self.assertEqual(qd.classify_unmapped(low, [30] * 40), "UNM_LOWCOMPLEX")
        adapter = "ACGTACGTACGT" + "AGATCGGAAGAGC" + "TTTT"
        self.assertEqual(qd.classify_unmapped(adapter, [30] * len(adapter)), "UNM_ADAPTER")
        noisy = "ATCGGCTAACTGACGTACGACTGGTCAA"
        self.assertEqual(qd.classify_unmapped(noisy, [5] * len(noisy)), "UNM_UNCLASS_LOWQ")
        self.assertEqual(qd.classify_unmapped(noisy, [30] * len(noisy)), "UNM_UNCLASS_HIGHQ")

    def test_ledger_closes_and_splits_capture(self):
        bed = qd.load_bed(os.devnull) if False else {"chr1": [(100, 200)]}
        acc = qd.Accumulator(bed, r3=6)
        proper = 0x2 | 0x1
        # pair on target
        acc.add(Read("p", proper | 0x40, pos=120, tlen=150))
        acc.add(Read("p", proper | 0x80 | 0x10, pos=140, tlen=-150))
        # both unmapped, one low quality and one poly-G
        noisy = "ATCGGCTAACTGACGTACGACTGGTCAA"
        acc.add(Read("u", 0x4 | 0x8 | 0x40, seq=noisy, qual=[5] * len(noisy)))
        acc.add(Read("u", 0x4 | 0x8 | 0x80, seq="G" * 30, qual=[30] * 30))
        # improper inter-chrom
        acc.add(Read("i", 0x1 | 0x40, pos=5000, mate_ref="chr2", tlen=0))
        acc.add(Read("i", 0x1 | 0x80, ref="chr2", pos=10, mate_ref="chr1", tlen=0))
        acc.finish()
        acc.fastp_reasons = [("too short", 0)]
        report = qd.build_report(acc, r3=6, r4=6, stored_aligned=None, stored_rate=None)
        self.assertEqual(report["counts"]["P1"], 2)
        self.assertEqual(report["counts"]["P5"], 2)
        self.assertEqual(report["counts"]["P2"], 2)
        self.assertEqual(report["counts"]["on"], 2)
        self.assertTrue(report["checks"][0]["pass"])
        self.assertTrue(any(row["code"] == "I1" and row["n"] == 2 for row in report["improper"]))
        classes = {row["class"] for row in report["unmapped"]}
        self.assertIn("UNM_LOWCOMPLEX", classes)
        self.assertIn("UNM_UNCLASS_LOWQ", classes)

    def test_fastp_reason_counts(self):
        before, after, reasons = qd.fastp_parts({
            "summary": {"before_filtering": {"total_reads": 10}, "after_filtering": {"total_reads": 7}},
            "filtering_result": {"low_quality_reads": 2, "too_short_reads": 1},
        })
        self.assertEqual((before, after), (10, 7))
        self.assertEqual(reasons[0], ("low quality", 2))


if __name__ == "__main__":
    unittest.main()
