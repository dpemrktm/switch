# 스위치 세일 v1.0.0

## 설치 (GitHub)
1. 새 저장소 생성 (Public, 예: switch-sale)
2. 압축을 풀어 파일 업로드. `.github/workflows/collect.yml` 은 업로드에서 빠지기 쉬우니
   Add file > Create new file 에서 이 경로를 그대로 입력하고 내용을 붙여넣기
3. Settings > Pages > Source 를 **GitHub Actions** 로 선택
4. Actions > collect > Run workflow
5. 로그 마지막 줄의 "저장 N개 | 장르 ... | 인원 ... | 이미지 ..." 확인
6. 휴대폰에서 Pages 주소 열기 > 홈 화면에 추가

## 참고
- 비공식 경로를 사용하므로 닌텐도 사이트가 바뀌면 수집이 실패할 수 있습니다 (기존 데이터는 유지).
- 전체 게임 상세정보는 하루 최대 1,200개씩 채워집니다. 세일 게임이 먼저입니다.
- "최근 세일"은 수집 시작 이후 기록 중 90일 이내입니다.
- 찜 목록은 그 휴대폰의 브라우저에만 저장됩니다.
