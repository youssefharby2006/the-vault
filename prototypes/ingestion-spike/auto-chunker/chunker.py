import shutil
import subprocess
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
INPUT_DIR = SCRIPT_DIR / "test_post_ingested_output"
OUTPUT_DIR = SCRIPT_DIR / "test_chunked_output"


def chunk_preprocessed_files() -> list[Path]:
    if not INPUT_DIR.is_dir():
        raise FileNotFoundError(f"Input directory does not exist: {INPUT_DIR}")

    markdown_files = sorted(INPUT_DIR.glob("*.md"))
    if not markdown_files:
        raise FileNotFoundError(f"No Markdown files found in: {INPUT_DIR}")

    npx = shutil.which("npx")
    if npx is None:
        raise RuntimeError("npx is not installed or is not available on PATH")

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    reports: list[Path] = []

    for markdown_file in markdown_files:
        report_path = OUTPUT_DIR / f"{markdown_file.stem}_chunks-report.txt"
        subprocess.run(
            [
                npx,
                "@seifkhaled/auto-embed",
                "embed",
                str(markdown_file),
                "--show-chunks",
                "--out",
                str(report_path),
            ],
            check=True,
        )
        reports.append(report_path)
        print(f"Chunked {markdown_file.name} -> {report_path.name}")

    return reports


if __name__ == "__main__":
    generated_reports = chunk_preprocessed_files()
    print(f"Wrote {len(generated_reports)} reports to {OUTPUT_DIR}")
