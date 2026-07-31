from dataclasses import dataclass
from typing import Optional
from app.services.diff_parser import ParsedDiff, ParsedFile

CHUNK_BYTES: int = 65536


@dataclass(frozen=True)
class DiffChunk:
    index: int
    files: tuple[ParsedFile, ...]
    raw_text: str
    input_bytes: int
    oversized_single_file: bool


def chunk_parsed_diff(
    parsed_diff: ParsedDiff,
    chunk_bytes: int = CHUNK_BYTES,
) -> list[DiffChunk]:
    """
    Splits a ParsedDiff into deterministic file-boundary chunks of at most chunk_bytes UTF-8 bytes.
    
    Rules:
    - Splitting occurs strictly on file boundaries (a ParsedFile is never split).
    - Single file with raw_text > chunk_bytes becomes an isolated single-file chunk.
    - Files maintain original order.
    - Empty ParsedDiff returns [].
    - chunk_bytes must be a positive non-boolean integer.
    - Does not mutate input ParsedDiff or ParsedFile objects.
    """
    if isinstance(chunk_bytes, bool):
        raise TypeError("chunk_bytes cannot be a boolean.")
    if not isinstance(chunk_bytes, int):
        raise TypeError(f"chunk_bytes must be an integer, got {type(chunk_bytes).__name__}.")
    if chunk_bytes <= 0:
        raise ValueError(f"chunk_bytes must be a positive integer, got {chunk_bytes}.")

    if not isinstance(parsed_diff, ParsedDiff):
        raise TypeError(f"parsed_diff must be a ParsedDiff instance, got {type(parsed_diff).__name__}.")

    if not parsed_diff.files:
        return []

    chunks: list[DiffChunk] = []
    current_files: list[ParsedFile] = []
    current_bytes: int = 0

    for file_item in parsed_diff.files:
        file_bytes = len(file_item.raw_text.encode("utf-8"))

        if not current_files:
            if file_bytes > chunk_bytes:
                chunks.append(DiffChunk(
                    index=len(chunks),
                    files=(file_item,),
                    raw_text=file_item.raw_text,
                    input_bytes=file_bytes,
                    oversized_single_file=True,
                ))
            else:
                current_files.append(file_item)
                current_bytes = file_bytes
        else:
            candidate_bytes = current_bytes + file_bytes

            if candidate_bytes <= chunk_bytes:
                current_files.append(file_item)
                current_bytes = candidate_bytes
            else:
                # Close current chunk
                current_raw = "".join(f.raw_text for f in current_files)
                chunks.append(DiffChunk(
                    index=len(chunks),
                    files=tuple(current_files),
                    raw_text=current_raw,
                    input_bytes=current_bytes,
                    oversized_single_file=False,
                ))

                if file_bytes > chunk_bytes:
                    chunks.append(DiffChunk(
                        index=len(chunks),
                        files=(file_item,),
                        raw_text=file_item.raw_text,
                        input_bytes=file_bytes,
                        oversized_single_file=True,
                    ))
                    current_files = []
                    current_bytes = 0
                else:
                    current_files = [file_item]
                    current_bytes = file_bytes

    if current_files:
        current_raw = "".join(f.raw_text for f in current_files)
        chunks.append(DiffChunk(
            index=len(chunks),
            files=tuple(current_files),
            raw_text=current_raw,
            input_bytes=current_bytes,
            oversized_single_file=False,
        ))

    return chunks
