process LONGITUDINAL_ANALYSIS {
    tag "$sample_id"
    label 'process_medium'
    publishDir { "${params.outdir}/${sample_id}/output/longitudinal" }, mode: params.publish_dir_mode

    input:
    tuple val(sample_id), path(followup_bam), path(followup_bai), path(reporters_txt)
    path  target_bed
    path  blocklist
    val   bsgenome

    output:
    tuple val(sample_id), path("${sample_id}_longitudinal_analysis.csv"), emit: results

    script:
    """
    # ucsc.hg38.primary.fasta includes decoy/EBV contigs (chrUn_KN707xxx_decoy, chrEBV, …)
    # that are absent from ${bsgenome}.  ctDNAtools::test_ctDNA reads chromosome names from
    # the BAM *header* (@SQ lines), so we must strip those entries too — not just the reads.
    Rscript -e "library('${bsgenome}', character.only=TRUE); write(as.character(GenomeInfoDb::seqnames(get('${bsgenome}'))), stdout())" \
        > bsgenome_chrs.txt

    keep_chrs=\$(samtools view -H ${followup_bam} | \
        grep '^@SQ' | awk -F'\\t' '{print \$2}' | cut -d: -f2 | \
        grep -Fxf bsgenome_chrs.txt | tr '\\n' ' ')

    # Step 1: extract only reads aligned to kept chromosomes
    samtools view -b ${followup_bam} \$keep_chrs > reads_only.bam

    # Step 2: rebuild header retaining only the matching @SQ lines
    samtools view -H ${followup_bam} | \
        awk 'BEGIN{while((getline line < "bsgenome_chrs.txt") > 0) keep[line]=1}
             /^@SQ/{split(\$2,a,":"); if(a[2] in keep) print; next}
             {print}' > filtered_header.sam

    # Step 3: apply the stripped header so the BAM contains no decoy @SQ entries
    samtools reheader filtered_header.sam reads_only.bam > analysis.bam
    samtools index analysis.bam

    Rscript \${KAPA_NHL_R}/longitudinal_analysis.R \
        --reporters        ${reporters_txt} \
        --sample_bam       analysis.bam \
        --target_bed       ${target_bed} \
        --blocklist        ${blocklist} \
        --blist_type       ${params.la_blist_type} \
        --output           ${sample_id}_longitudinal_analysis.csv \
        --reference        ${bsgenome} \
        --reads_threshold  ${params.la_reads_threshold} \
        --pvalue_threshold ${params.la_pvalue_threshold} \
        --vaf_threshold    ${params.la_vaf_threshold} \
        --n_sim            ${params.la_n_sim} \
        --read_min_bq      30 \
        --read_min_mq      30 \
        --read_max_dp      20000
    """
}
