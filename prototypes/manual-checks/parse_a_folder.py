from pathlib import Path

from documents.parser import DocumentParser


def test_documents(folder_path: str):
    parser = DocumentParser()
    folder = Path(folder_path)

    for file_path in folder.iterdir():
        if not file_path.is_file():
            continue

        print("\n" + "=" * 70)
        print(f"TESTING: {file_path.name}")
        print("=" * 70)

        try:
            parsed = parser.parse(
                filename=file_path.name,
                data=file_path.read_bytes(),
            )

            print("\nNAME:")
            print(parsed.name)

            print("\nTYPE:")
            print(parsed.file_type)

            print("\nMETADATA:")
            print(parsed.metadata)

            print("\nCONTENT:")
            print(parsed.content[:1000])

        except Exception as exc:
            print("\nERROR:")
            print(exc)


test_documents("test_files")