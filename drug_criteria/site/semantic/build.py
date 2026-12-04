import json
from hashlib import file_digest
from pathlib import Path
from shutil import copyfile

from drug_criteria.search.semantic.build import COMMIT, DIM, MODEL, model_files
from drug_criteria.site.publish import publish_output


ASSETS = Path(__file__).resolve().parents[1] / "assets/semantic"
MODEL_CONFIG = ("config.json", "tokenizer_config.json")
RUNTIME_FILES = ("transformers.min.js", "ort-wasm-simd-threaded.jsep.mjs", "ort-wasm-simd-threaded.jsep.wasm")


def copy_files(sources, target):
    for name, source in sources.items():
        destination = target / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        copyfile(source, destination)


def build_preview(output, index, model, runtime):
    def prepare(staged):
        copy_files({name: index / name for name in ("index.json", "index.bin")}, staged / "embeddings")
        manifest = json.loads((staged / "embeddings/index.json").read_text(encoding="utf-8"))
        with (staged / "embeddings/index.bin").open("rb") as stream:
            checksum = file_digest(stream, "sha256").hexdigest()
        if (manifest["model"] != MODEL or manifest["commit"] != COMMIT or manifest["dimensions"] != DIM
                or manifest["binary_sha256"] != checksum):
            raise ValueError("색인 모델 또는 바이너리 해시가 일치하지 않습니다.")
        models = model_files(model, index)
        models.update({name: model / name for name in MODEL_CONFIG})
        copy_files(models, staged / "models" / MODEL)
        copy_files({name: runtime / name for name in RUNTIME_FILES}, staged / "runtime")
        copy_files({name: ASSETS / name for name in ("page.mjs", "search.mjs", "model-worker.mjs", "style.css")},
                   staged)
        copyfile(Path(__file__).with_name("index.html"), staged / "index.html")
        return len(manifest["items"])

    return publish_output(output, prepare, lambda count: None, replace_output=False)
