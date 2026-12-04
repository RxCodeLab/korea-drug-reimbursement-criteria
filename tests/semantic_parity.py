"""Write Python reference vectors for the Node Transformers.js comparison."""
import json
import sys
from pathlib import Path

from drug_criteria.search.semantic.build import MAX_TOKENS, Encoder, model_files

queries = [
    "당뇨 SGLT2 병용 급여", "류마티스 생물학적제제 교체투여", "타그리소 T790M",
    "갱년기 진단 FSH E2 LH 한번에 청구", "MRI", "이상지질혈증 ㎎/㎗",
    "HER2 양성 위암 3차", "수면 무호흡으로 양압기 쓰면?", "프롤리아",
    "키트루다\n＋pemetrexed",
]
passages = [
    "당뇨병용제\nⅡ. 약제\n경구 당뇨병용제 병용 투여",
    "보험급여\n로봇을 사용한 보행훈련의 급여기준",
    "치매척도검사 2종(GDS, CDR) 인정여부",
    "osimertinib\n비소세포폐암\n투여단계: 2차 이상",
    "비침습적 방법으로 실시한 CPAP 요법 수가 산정",
    "요양급여 적용일 2026. 12. 3.\n좌심실 박출률 ≤ 40%",
    "Sacubitril· Valsartan 경구제",
    "Pola-R-CHP\n미만성 거대 B세포 림프종",
    "難聴の人工内耳、성인과 소아",
    "요양급여 검사 기준\n" * 100,
]

def main():
    if len(sys.argv) != 3:
        print("건너뜀: 로컬 모델 및 Python 참조 벡터 출력 경로가 필요합니다.")
        return
    model_dir, output = map(Path, sys.argv[1:])
    try:
        paths = model_files(model_dir, output.parent)
        encoder = Encoder(paths, 4)
    except (FileNotFoundError, ImportError) as error:
        print(f"건너뜀: {error}")
        return
    texts = [f"query: {query}" for query in queries] + [f"passage: {passage}" for passage in passages]
    ids = [encoder.tokenizer.encode(text).ids[:MAX_TOKENS] for text in texts]
    vectors = [encoder.vector(tokens).tolist() for tokens in ids]
    with output.open("w", encoding="utf-8") as stream:
        json.dump({"texts": texts, "token_ids": ids, "vectors": vectors}, stream, ensure_ascii=False)


if __name__ == "__main__":
    main()
