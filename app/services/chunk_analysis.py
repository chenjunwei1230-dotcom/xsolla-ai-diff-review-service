from dataclasses import dataclass
from app.providers.base import BaseProvider
from app.providers.models import Finding
from app.services.diff_chunker import CHUNK_BYTES, chunk_parsed_diff
from app.services.diff_parser import ParsedDiff
from app.services.finding_finalizer import DEFAULT_MAX_FINDINGS, finalize_findings


@dataclass(frozen=True)
class ChunkAnalysisResult:
    findings: list[Finding]
    chunks_count: int


def analyze_diff_in_chunks(
    parsed_diff: ParsedDiff,
    provider: BaseProvider,
    max_findings: int = DEFAULT_MAX_FINDINGS,
    chunk_bytes: int = CHUNK_BYTES,
) -> ChunkAnalysisResult:
    """
    Orchestrates chunking and multi-chunk analysis.
    
    Flow:
    1. Chunk the ParsedDiff using chunk_parsed_diff.
    2. Run provider.analyze on each chunk completely.
    3. Combine all raw findings across chunks.
    4. Apply finalize_findings once over the combined full result.
    5. Return ChunkAnalysisResult with finalized findings and total chunk count.
    """
    chunks = chunk_parsed_diff(parsed_diff, chunk_bytes=chunk_bytes)

    all_raw_findings: list[Finding] = []
    for chunk in chunks:
        chunk_diff = ParsedDiff(files=list(chunk.files))
        chunk_findings = provider.analyze(chunk_diff)
        all_raw_findings.extend(chunk_findings)

    finalized = finalize_findings(all_raw_findings, max_findings=max_findings)

    return ChunkAnalysisResult(
        findings=finalized,
        chunks_count=len(chunks),
    )
