# KRX TOP10 자동 추천 문자

ChatGPT에서 만든 `krx-top10` 자료를 한 파일(`krx_top10.py`)로 정리한 것입니다.
조건과 점수 계산식은 기존과 같습니다.

## 무엇을 하나

1. KRX 공식 Open API로 코스피·코스닥 전 종목 일별 시세를 약 290일치 모읍니다(받은 날짜는 `cache/`에 저장해 다시 받지 않음).
2. 공개 수급 CSV(외국인·기관 1/5/20일 순매수)를 받습니다.
3. 조건을 통과한 종목만 점수를 매깁니다.
   - 월간(20거래일) 수익률 0% 이상 3% 미만
   - 최근 20거래일 중 거래량이 직전 20일 평균의 3배 이상인 날이 있음
   - A(25): 종가가 20·60·120일선 위, 60일선 상승
   - C(30): 급증 후 수익률, 급증 배율, 급증일 거래대금
   - B(30): 외국인·기관 각각 1일/5일/20일 순매수 여부
4. A+B+C(85점) 상위 10종목을 솔라피 문자(장문)로 보냅니다.

### 기존과 달라진 점
- 파일 20여 개(백업·수정본)를 하나로 합쳤습니다.
- ETF·ETN·스팩·우선주·리츠를 자동으로 뺍니다(기존엔 "별도 확인 필요"였음).
- 깨져 있던 문자 문구를 한글로 다시 썼습니다.
- 재시도가 실행 하나 안에서 이뤄집니다(15분 간격, `--wait` 분까지).
- 안전장치는 그대로입니다: 가격 기준일과 수급 기준일이 다르면 보내지 않고, 같은 날짜는 두 번 보내지 않습니다.

## 실행해 보기

```bash
pip install -r requirements.txt
python krx_top10.py            # 미리보기만 (문자 안 보냄)
python krx_top10.py --send     # 실제 발송
```

## 필요한 값 (직접 등록)

| 이름 | 내용 |
|---|---|
| `KRX_AUTH_KEY` | KRX 정보데이터시스템 Open API 인증키 (유가증권·코스닥 일별매매정보 이용 신청 필요) |
| `SOLAPI_API_KEY` | 솔라피 API Key |
| `SOLAPI_API_SECRET` | 솔라피 API Secret |
| `SOLAPI_FROM` | 솔라피에 등록한 발신번호 (예: 01012345678) |
| `SOLAPI_TO` | 받을 번호, 여러 개면 쉼표로 구분 |

### 방법 1. GitHub Actions (서버 없이 무료)
1. GitHub에 비공개 저장소를 만들고 이 폴더 내용을 올립니다(`.github/workflows/krx_top10.yml` 포함).
2. 저장소 Settings → Secrets and variables → Actions → New repository secret 에서 위 5개를 등록합니다.
3. Actions 탭 → "KRX TOP10 문자" → Run workflow 로 미리보기를 먼저 돌려 봅니다(send 체크 해제).
4. 이후 평일 18:30(한국시간)에 자동 실행되고, 데이터가 늦으면 20:30까지 재시도합니다.

### 방법 2. 기존 서버(/opt/krx-top10) cron
`.env`에 위 값을 넣고 아래 한 줄로 기존 cron 항목을 바꿉니다(서버 시간이 UTC 기준).

```
30 9 * * 1-5 cd /opt/krx-top10 && /usr/bin/flock -n /tmp/krx_top10.lock /bin/bash -c 'set -a; . ./.env; set +a; ./venv/bin/python3 krx_top10.py --send --wait 120' >> top10.log 2>&1
```

## 주의
- 수급 CSV는 KRX 공식이 아닌 제3자(kexportstars.com, CC BY 4.0) 자료입니다. 그쪽이 갱신을 멈추면 문자가 나가지 않습니다(오래된 자료로 대신 보내지 않음).
- KRX 비수정 종가라 분할·병합·권리락 종목은 왜곡될 수 있습니다.
- 탐색용 잠정순위이며 투자 판단은 본인 책임입니다.
