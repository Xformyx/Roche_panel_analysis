# DNA/Exome QC 항목 계산 정의

화면의 Alignment Rate 43.4%는 BAM 안에서 계산한 mapping rate가 아닙니다. fastp에 들어간 read 수 대비, 1차 BWA 뒤 proper pair만 남긴 BAM의 PF aligned read 수입니다.

DNA/Exome QC만 해당합니다. RNA는 STAR의 uniquely mapped %를 따로 씁니다.

## 숫자가 나오는 두 BAM

| 화면 이름 | 실제 파일 | 들어 있는 read |
|---|---|---|
| Aligned | 1차 `bwa mem -Y` 출력 | `samtools view -f2`로 proper pair만 남음. unmapped, 한쪽만 mapped, improper pair는 이 파일에 없습니다. |
| UMI Deduped | UMI 사용 시 consensus를 다시 정렬한 BAM | 2차 BWA는 unmapped를 유지합니다. UMI를 끄면 MarkDuplicates로 duplicate를 제거한 BAM입니다. |

UMI를 쓸 때의 순서는 다음과 같습니다.

원본 FASTQ → (용량이 크면 seqtk) → UMI 추출 `3M3S+T 3M3S+T` → SamToFastq → fastp → 1차 BWA(`-f2`) → UMI grouping(MAPQ ≥ 20) → consensus → 2차 BWA

fastp 기본 옵션은 `-g -W 5 -q 20 -u 40 -x -3 -l 75 -c`입니다. 집계 단위는 pair가 아니라 read(R1+R2)입니다. 1차 BAM의 Alignment Rate에는 duplicate가 포함되고, vendor QC fail은 Picard PF에서 빠집니다. 이 파이프라인의 FASTQ는 보통 전부 PF입니다.

## 상단 Key Metrics

| 화면 항목 | 계산 | 기준 파일 |
|---|---|---|
| Throughput (Mb) | fastp 입력 총 base ÷ 10⁶ | fastp `before_filtering`. 서브샘플을 했으면 서브샘플 후입니다. |
| **Alignment Rate (%)** | **1차 BAM Picard `PAIR.PF_READS_ALIGNED` ÷ fastp 입력 read 수 × 100** | 분모는 fastp 필터 전입니다. UMI를 쓰면 UMI를 잘라 낸 뒤의 read 수입니다. |
| On-Target % (Capture ±250bp) | Picard `PCT_SELECTED_BASES` × 100 | HsMetrics. UMI deduped BAM이 있으면 그 파일을 쓰고, 없으면 1차 BAM을 씁니다. |
| On-Target Coverage (x) | Picard `MEAN_TARGET_COVERAGE` | 위와 같은 BAM |
| Coverage Uniformity (≥100x) | Picard `PCT_TARGET_BASES_100X` × 100 | 위와 같은 BAM. target base 중 depth ≥ 100인 비율입니다. |
| Duplication (%) | 1차 BAM의 MarkDuplicates `PERCENT_DUPLICATION` × 100 | UMI consensus 중복률이 아닙니다. |

Alignment Rate와 On-Target Reads %는 1차 BAM입니다. Coverage, Uniformity, Capture ±250bp는 consensus BAM이 있으면 consensus 기준입니다. 같은 화면의 숫자가 서로 다른 단계입니다.

## Alignment 탭과 상단 Alignment Rate는 다른 값

Alignment 탭의 Alignment Rate는 Picard `PCT_PF_READS_ALIGNED`입니다.

```
PF_READS_ALIGNED ÷ PF_READS
```

분모는 그 BAM에 남아 있는 read입니다. 1차 BAM은 `-f2` 이후라 이 값은 보통 100%에 가깝습니다. 상단 43.4%는 이 값이 아니라, 그 분자만 가져다 fastp 입력 read로 나눈 값입니다.

탭의 나머지 Picard PAIR 지표는 같은 행에서 옵니다.

- Mismatch Rate: `PF_MISMATCH_RATE`. reference와 다른 base 비율이며 indel은 빠집니다.
- Chimera Rate: `PCT_CHIMERAS`
- Adapter Rate: `PCT_ADAPTER`. 정렬된 read에 남은 adapter입니다.
- Paired Alignment: `PCT_READS_ALIGNED_IN_PAIRS`
- Strand Balance, Mean Read Length: 같은 PAIR 행

R1/R2를 나누지 않고 PAIR 한 행만 읽습니다. Secondary·supplementary를 걸러내는 추가 옵션은 없습니다.

## On-target은 세 가지입니다

### On-Target Reads % (Capture / Primary)

- 분자: GATK CountReads. mapped이면서 secondary가 아닌 read 중 해당 BED와 겹치는 수. MAPQ, base quality, duplicate 필터는 없습니다.
- 분모: 1차 BAM Picard `PAIR.TOTAL_READS`. raw read도 아니고, PF aligned read도 아닙니다.
- Capture BED와 Primary BED를 각각 세고, 둘 다 1차 BAM 기준입니다. UMI deduped 개수는 Coverage 탭에만 따로 나옵니다.

### On-Target % (Capture ±250bp)

Picard `PCT_SELECTED_BASES`입니다. 정렬된 PF base 중 bait 위이거나 bait 양쪽 250bp 안에 있는 base 비율입니다. read 비율이 아닙니다. 이 파이프라인은 HsMetrics의 bait interval과 target interval에 같은 capture interval list를 넣습니다. ±250bp는 BED padding이 아니라 Picard의 near-bait 정의입니다.

### On-Target Rate (Bases)

Picard `PCT_USABLE_BASES_ON_TARGET`입니다. target 위에 놓인 base 비율입니다.

같은 HsMetrics에서 Mean/Median Target Coverage, Fold Enrichment, Fold-80, Zero Coverage Targets, `PCT_TARGET_BASES_{1,10,20,30,50,100,250,500,1000}X`도 읽습니다. 상단 Coverage는 UMI deduped 파일이 있으면 그 파일입니다.

## 나머지 탭

### Trimming (fastp)

필터 전후 read 수, base 수, Q20, Q30, GC, 필터 후 R1/R2 평균 길이. 제거 수는 low quality, too short, passed filter, adapter trimmed read입니다. 화면은 R1/R2 read 수를 따로 보여 주지 않습니다.

### Insert Size

각 BAM의 Picard CollectInsertSizeMetrics입니다. median, mean, mode, SD, min, pair 수입니다. 양쪽이 정렬된 pair만 대상입니다.

### Duplicates

1차 BAM에 대한 MarkDuplicates입니다. 검사한 pair 수, duplicate pair, optical duplicate, estimated library size, `PERCENT_DUPLICATION`.

### UMI

fgbio GroupReadsByUmi family histogram입니다. grouping 조건은 `min-map-q=20`, adjacency, edit 1입니다. MAPQ 20 미만은 family에 들어가기 전에 빠지므로, 이 손실은 상단 Alignment Rate에 포함되지 않습니다. Singleton 비율, mean/median family size, size ≥ 3·≥ 5 비율을 보여 줍니다. 화면의 UMI duplication rate는 다음입니다.

```
1 − (consensus BAM의 PF read 수 ÷ 1차 BAM의 PF read 수)
```

consensus read와 원래 read를 직접 비교한 값입니다. ClipBam의 overlap clip read·base 비율도 여기 있습니다. consensus 필터 기본값은 min reads 1, max read error 2.5%, max base error 10%, max no-call 10%, min base quality 20입니다.

### Mismatch Rate

consensus(또는 dedup) BAM과 capture BED에서 외부 `mismatch_rate.R`을 실행합니다. 조건은 MAPQ ≥ 30, base quality ≥ 30, depth ≤ 20,000, VAF threshold 0.05입니다. 화면은 전체 rate와 C>A, C>G, C>T, T>A, T>C, T>G를 각각 × 100해 %로 표시합니다. 이 R 스크립트는 현재 저장소에 없어서, 염기 분모의 정확한 정의는 그 스크립트에 있습니다.

서브샘플을 한 경우에는 원본 FASTQ 용량, 원본 read 수, 유지율도 같이 보여 줍니다. 원본 read 수는 서브샘플 전 FastQC이고, 위의 품질 지표 분모에는 들어가지 않습니다.
