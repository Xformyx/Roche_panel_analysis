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
    # that are absent from ${bsgenome}.  ctDNAtools::test_ctDNA asserts that every
    # chromosome in the BAM header exists in the BSgenome reference, so we first
    # subset the BAM to only chromosomes that are present in both.
    Rscript -e "library('${bsgenome}', character.only=TRUE); write(as.character(GenomeInfoDb::seqnames(get('${bsgenome}'))), stdout())" \
        > bsgenome_chrs.txt

    samtools view -H ${followup_bam} | \
        grep '^@SQ' | awk -F'\\t' '{print \$2}' | cut -d: -f2 > bam_header_chrs.txt

    keep_chrs=\$(grep -Fxf bsgenome_chrs.txt bam_header_chrs.txt | tr '\\n' ' ')
    samtools view -b ${followup_bam} \$keep_chrs > analysis.bam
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
