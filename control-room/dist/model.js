(function(root){
'use strict';
const STAGES=[
 {name:'Nhận Issue',code:'INTAKE',icon:'issue',gate:'Issue được người vận hành chỉ định. Nội dung Issue không phải lệnh được phép chạy.',artifact:'SPEC · RUBRIC · SHA GỐC'},
 {name:'Builder',code:'BUILD',icon:'cube',gate:'Chỉ sửa các tệp đã duyệt, trong worktree tách biệt. Có giới hạn lượt và thời gian.',artifact:'COMMIT 8AD4C27'},
 {name:'Reviewer',code:'REVIEW',icon:'eye',gate:'Agent khác đọc đúng commit vừa được nộp. Không dùng nhận xét cho SHA cũ.',artifact:'VERDICT · HEAD SHA'},
 {name:'Kiểm chứng',code:'VERIFY',icon:'shield',gate:'Phải có test thực sự chạy trên đúng commit. Mã thoát 0 hoặc lời “đã xong” không đủ.',artifact:'TEST COUNT · POLICY SHA'},
 {name:'PR & CI',code:'INTEGRATE',icon:'branch',gate:'Mở PR nháp. CI kiểm cây ghép với nhánh chính, tách biệt commit ứng viên.',artifact:'DRAFT PR · MERGE SHA'},
 {name:'Staging',code:'STAGING',icon:'box',gate:'Tải đúng gói đã kiểm, so SHA-256 trước khi chạy. Dừng để con người quyết định merge.',artifact:'ARTIFACT ID · DIGEST'}
];
function event(t,i,status,title,note,evidence){return {t,i,status,title,note,evidence}}
const clean=[
 event(1,0,'running','Đọc Issue đã duyệt','Chỉ nạp nội dung mẫu, không thực thi yêu cầu tùy ý.','issue #42 · author: owner'),
 event(3,0,'pass','Chốt phạm vi','Ghim yêu cầu, tiêu chí nghiệm thu và commit gốc.','spec sha256: 1d0a…c831'),
 event(5,1,'running','Cấp worktree cho builder','Một agent viết thay đổi trong bản sao sạch.','attempt 1/2 · timeout 70s'),
 event(10,1,'pass','Nhận commit ứng viên','Ghi commit thay vì tin lời “đã sửa xong”.','candidate: 8ad4c27'),
 event(11,2,'running','Bàn giao đúng commit','Reviewer đọc bản nộp, không tái sử dụng phiên của builder.','review target: 8ad4c27'),
 event(15,2,'pass','Reviewer chấp nhận','Kết quả review khớp SHA ứng viên.','review head = 8ad4c27'),
 event(16,3,'running','Mở bộ kiểm độc lập','Chạy trên checkout sạch của commit đã duyệt.','verifier pinned · 8ad4c27'),
 event(20,3,'pass','Đủ 9/9 ca mẫu','Có số test thực chạy và bằng chứng theo đúng SHA.','ran: 9 · passed: 9'),
 event(21,4,'running','Mở PR nháp','Chuyển qua CI, chưa merge vào nhánh chính.','draft PR #17 · no merge'),
 event(26,4,'pass','CI kiểm bản ghép đạt','Bản ghép ở CI khác commit của builder.','merge SHA: b71fd93 · CI: pass'),
 event(27,5,'running','Tải gói đã kiểm','Dùng mã gói cũ là sai, kể cả nếu màn hình vẫn trông giống.','artifact: 8813 · sha256'),
 event(31,5,'pass','Gói chạy được','SHA-256 khớp, chạy thử CLI đạt. Chờ người vận hành quyết định.','digest matched · no deploy')
];
const scenarios={
 smooth:{title:'Luồng đạt yêu cầu',desc:'Đi qua sáu trạm và dừng ở chỗ cần người duyệt.',events:clean},
 stale:{title:'Reviewer kiểm nhầm commit',desc:'Một review cho SHA cũ không thể thông qua bản mới.',events:[...clean.slice(0,5),event(15,2,'block','Review gắn với SHA cũ','Kết quả không áp dụng cho commit hiện tại. Dừng trước bộ kiểm và không mở PR.','expected 8ad4c27 · received 69c1b83')]},
 skip:{title:'Không có bằng chứng test',desc:'Tiến trình thoát mã 0 nhưng không có test thực chạy.',events:[...clean.slice(0,7),event(20,3,'block','Exit 0 nhưng test không chạy','Chữ xanh của tiến trình không chứng minh tiêu chí. Không mở PR.','exit 0 · tests executed: 0')]},
 readonly:{title:'Workspace chỉ đọc',desc:'Minh họa lỗi khởi động Codex đã gặp, không phải kết quả trực tiếp.',events:[...clean.slice(0,3),event(6,1,'block','Codex không khởi động','Workspace chỉ đọc. Không có commit, reviewer và test đều không chạy.','provider error · Read-only file system')]}
};
const text={wait:'Chờ',running:'Đang chạy',pass:'Đạt',block:'Bị chặn',skip:'Không chạy'};
function getState(key,index){
 const scenario=scenarios[key]||scenarios.smooth;
 const step=Math.max(0,Math.min(scenario.events.length,Number.isFinite(index)?Math.floor(index):0));
 const rows=scenario.events.slice(0,step);
 const states=STAGES.map(()=> 'wait'),last=STAGES.map(()=>null);
 for(const e of rows){states[e.i]=e.status;last[e.i]=e;}
 const current=rows.at(-1)||null;
 if(current?.status==='block') for(let i=current.i+1;i<states.length;i++)states[i]='skip';
 const finish=step===scenario.events.length;
 return {scenario,step,rows,states,last,current,finish,passed:states.filter(s=>s==='pass').length,
 agents:[1,2].filter(i=>rows.some(e=>e.i===i&&e.status==='running')).length,
 run:!step?'wait':current.status==='block'?'block':finish?'pass':'running'};
}
const api={STAGES,scenarios,text,getState};
if(typeof module==='object'&&module.exports)module.exports=api;else root.FactorySim=api;
})(globalThis);
