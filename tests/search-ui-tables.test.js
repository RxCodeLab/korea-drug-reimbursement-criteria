const test = require('node:test');
const assert = require('node:assert/strict');
const { page } = require('./search-ui-helpers.js');

const fixture=[
  [['구분',1,2,11]],
  [['A',2,1,12],['인정',1,1,16,[0,1]]],
  [['',1,1,0,[0,1]]],
];

test('renders compact table cells between intact notice text', () => {
  const {run}=page();
  const result=run(`{
    const before='📋 앞 문단\\n', text='구분\\nA\\n인정', after='\\n뒤 문단';
    noticeBody({body: before+text+after, table_views:[[before.length,before.length+text.length,'2제 요법',1,${JSON.stringify(fixture)}]]})}`);
  const [before,section,after]=result.body.children;
  assert.deepEqual(before.children,['📋 앞 문단\n']);
  assert.deepEqual(after.children,['\n뒤 문단']);
  const [tools,scroll,facts]=section.children;
  assert.equal(tools.children[0].textContent,'2제 요법');
  assert.equal(scroll.tabIndex,0);
  assert.equal(facts.hidden,true);
  const [table]=scroll.children;
  const [caption,thead,tbody]=table.children;
  assert.equal(table.tagName,'TABLE');
  assert.equal(caption.textContent,'2제 요법');
  const [header]=thead.children[0].children;
  assert.equal(header.tagName,'TH');
  assert.equal(header.scope,undefined);
  assert.equal(header.colSpan,2);
  const [label,mark]=tbody.children[0].children;
  assert.equal(label.rowSpan,2);
  assert.equal(label.scope,undefined);
  assert.equal(label.dataset.first,'');
  assert.ok(header.id&&label.id&&header.id!==label.id);
  assert.equal(mark.getAttribute('headers'),`${header.id} ${label.id}`);
  assert.equal(mark.children[0].textContent,'✓ ');
  assert.equal(mark.children[1],'인정');
  assert.deepEqual(tbody.children[1].children[0].children,['']);
  const second=run("renderTable('다른 표',1,[[['제목',1,2,3]]],{})");
  assert.notEqual(second.children[1].children[0].children[1].children[0].children[0].id,header.id);
});

test('structured table text includes revision identity, header paths and exact cell values once', () => {
  const {run}=page();
  const output=run(`NoticeTables.format({
      title:'테스트 기준',effective_date:'20261201',notice_number:'2026-242',
      url:'https://www.law.go.kr/LSW/admRulLsInfoP.do?admRulSeq=123'
    },'치료 표',NoticeTables.structure([
      [['구분',2,1,9],['치료약제',1,2,3]],
      [['약제 A',1,1,1],['약제 B',1,1,1]],
      [['공통 대상',2,1,12],['문장 1\\r\\n  문장 2',1,1,0,[1,2,4]],['',1,1,0]],
      [['용량',1,2,0,[1,2,3,4]]]
    ],2))`);
  assert.equal(output.split('\n').slice(0,5).join('\n'),[
    '기준명: 테스트 기준','시행일: 2026-12-01','고시번호: 2026-242',
    '개정 공식 URL: https://www.law.go.kr/LSW/admRulLsInfoP.do?admRulSeq=123','표: 치료 표',
  ].join('\n'));
  assert.equal((output.match(/^R3C1 .* = 공통 대상$/gm)||[]).length,1);
  assert.match(output,/R3C1 · 병합 2행 × 1열/);
  assert.match(output,/R3C2 · "치료약제" > "약제 A" > "공통 대상" · 원문 2줄\n문장 1\r\n  문장 2/);
  assert.match(output,/R3C3 · "치료약제" > "약제 B" > "공통 대상" = \(빈칸\)/);
  assert.match(output,/레코드 2 · 원문 행 4\n앞 행의 병합 셀 참조: R3C1\nR4C2 · 병합 1행 × 2열/);
});

test('simple record rows use implicit column headers and share bytes with the detail grid', () => {
  const {run}=page();
  const output=run(`{
    const identity={title:'코아가덱스',effective_date:'20261201',notice_number:'2026-1',url:'https://www.law.go.kr/'};
    const caption='출혈의 예방';
    const source=[
      [['연령',1,1,9],['최초 투여량',1,1,1],['추가 관리',1,1,1]],
      [['어린이',1,1,8],['40 IU/kg',1,1,0],['최저혈액치 모니터링',2,1,0]],
      [['청소년',1,1,8],['25 IU/kg',1,1,0]],
    ];
    const search=renderTable(caption,1,source,identity);
    search.children[0].children[1].children.at(-2).fire('click');
    const staticGrid={tHead:{rows:[{}]},rows:source.map((row,r)=>({cells:row.map(
      ([textContent,rowSpan,colSpan,flags],c)=>({
        textContent,rowSpan,colSpan,id:r===0?'detail-h'+c:'',
        tagName:r===0?'TH':'TD',hasAttribute:name=>name==='data-first'&&Boolean(flags&8),
        getAttribute:()=>null,
      })
    )}))};
    const [headers,rows]=NoticeTables.readGrid(staticGrid);
    const detail=NoticeTables.format(identity,caption,NoticeTables.structure(rows,headers));
    ({detail,search:search.children.at(-1).textContent});
  }`);
  assert.equal(output.detail,output.search);
  assert.match(output.detail,/레코드 1 · 원문 행 2\nR2C1 · "연령" = 어린이\nR2C2 · 열 머리글: "최초 투여량" · 행 머리글: "어린이" = 40 IU\/kg/);
  assert.match(output.detail,/R2C3 · 병합 2행 × 1열 · 열 머리글: "추가 관리" · 행 머리글: "어린이" \| "청소년" = /);
  assert.match(output.detail,/레코드 2 · 원문 행 3\n앞 행의 병합 셀 참조: R2C3/);
  assert.equal((output.detail.match(/= 최저혈액치 모니터링/g)||[]).length,1);
});

test('assessment rows retain visually labeled primary and supplementary tools', () => {
  const {run}=page();
  const result=run(`{
    const source=[
      [['투여 시점 연령',1,1,8],['운동\\n상태',1,1,0],['주평가도구',1,1,0],['보조평가도구',1,1,0]],
      [['24개월 이하',2,1,8],['Sitter',1,1,0],['CHOP-INTEND',1,1,0],['HINE-2',2,1,0]],
      [['Non-sitter',1,1,0],['HFMSE',1,1,0]],
    ];
    const section=renderTable('운동기능 평가도구',0,source,{});
    ({
      copy:NoticeTables.format({},'운동기능 평가도구',NoticeTables.structure(source,0)),
      records:section.children[1].children.map(record=>record.textContent),
    });
  }`);
  assert.match(result.copy,/R2C4 · 병합 2행 × 1열 · 열 머리글: "보조평가도구" · 행 머리글: "24개월 이하" > "Sitter" \| "24개월 이하" > "Non-sitter" = HINE-2/);
  assert.match(result.copy,/앞 행의 병합 셀 참조: R2C1, R2C4/);
  assert.equal(result.records.length,2);
  assert.equal(result.records[1],'24개월 이하Non-sitter주평가도구HFMSE보조평가도구HINE-2');
});

test('forms use an in-grid title and carry merged parent labels with each input slot', () => {
  const {run}=page();
  const output=run(`{
    const source=[
      [['',1,4,0]],
      [['검사 기록',1,4,0]],
      [['검사 묶음',3,1,0],['검사 A',3,1,0],['일자 (   )',1,2,0]],
      [['검체',1,1,0],['□ 기타',1,1,0]],
      [['결과',1,1,0],['□ 양성',1,1,0]],
    ];
    const section=renderTable('앞 문단',0,source,{});
    const [tools,reading,original]=section.children;
    ({title:tools.children[0].textContent,reading:reading.textContent,mode:tools.children[1].children[0].textContent,
      copy:NoticeTables.format({},'앞 문단',NoticeTables.structure(source,0))});
  }`);
  assert.equal(output.title,'검사 기록');
  assert.equal(output.mode,'읽기 보기');
  assert.equal(output.reading,'검사 묶음검사 A일자 (   )검체□ 기타결과□ 양성');
  assert.match(output.copy,/^표: 검사 기록$/m);
  assert.match(output.copy,/^R5C4 · 필드 경로: "검사 묶음" \(R3C1\) > "검사 A" \(R3C2\) · 필드: "결과" \(R5C3\) · 입력 자리 1 = □ 양성$/m);
});

test('matrix copy gets both paths even when explicit links omit the merged row labels', () => {
  const {run}=page();
  const copy=run(`NoticeTables.format({},'약제 표',NoticeTables.structure([
    [['내성 약제',2,2,3],['치료약제',1,2,3]],
    [['약제 A',1,1,1],['약제 B',1,1,1]],
    [['분류',2,1,0],['원인 A',1,1,0],['인정',1,1,0,[1,2]],['',1,1,0]],
    [['원인 B',1,1,0],['인정',1,1,0,[1,2]],['',1,1,0]],
  ],2))`);
  assert.match(copy,/^R4C3 · 열 머리글: "치료약제" > "약제 A" · 행 머리글: "분류" > "원인 B" = 인정$/m);
  assert.match(copy,/^R4C4 · 열 머리글: "치료약제" > "약제 B" · 행 머리글: "분류" > "원인 B" = \(빈칸\)$/m);
});

test('a short first line of a long full-width first cell names the table', () => {
  const {run}=page();
  const output=run(`NoticeTables.format({title:'결핵 서식'},'별지 > ⑱ 치료 중 결핵으로 인한 폐절제술 시행여부 및 시행일자를 기재',NoticeTables.structure([
      [['이해관계확인서\\n본인은 위 신청 건의 심의와 관련하여 다음 사항에 대한 이해관계가 없음을 확인합니다.',1,2,0]],
      [['문항',1,1,0],['예 / 아니오',1,1,0]]
    ],0))`);
  assert.match(output,/^표: 이해관계확인서$/m);
});

test('compact reviewed questions group answers and notes while retaining the source table', () => {
  const {run}=page();
  const section=run(`{
    matchMedia=()=>({matches:true});
    renderTable('질의응답',1,[
      [['연번',1,1,9],['질의',1,1,1],['답변',1,1,1],['비고',1,1,1]],
      [['1',1,1,8],['질문',1,1,0],['답변 원문',1,1,0],['보완',1,1,0]],
    ],{attribution:'보건복지부'});
  }`);
  const [tools,reading,original]=section.children;
  assert.equal(reading.hidden,false);
  assert.match(reading.textContent,/1질의질문답변답변 원문비고보완/);
  assert.equal(original.hidden,true);
  tools.children[1].children.find(button=>button.textContent==='원문 보기').fire('click');
  assert.equal(reading.hidden,true);
  assert.equal(original.hidden,false);
});
