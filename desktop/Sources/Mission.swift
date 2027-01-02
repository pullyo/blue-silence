import SwiftUI
import AppKit
import UniformTypeIdentifiers

struct MissionSetupPanel: View {
    @ObservedObject var engine:DesktopEngine
    let item:ProjectTask
    @State private var expanded=false
    @State private var paths=""
    @State private var objectiveOnly=false
    @State private var tests=""
    @State private var acceptance=""
    @State private var imported:String?
    @State private var importName=""
    @State private var options=StudioSpec(jobs:4,budget:64)
    private var testNames:[String] { tests.split(separator:",").map{$0.trimmingCharacters(in:.whitespacesAndNewlines)} }
    private var pathNames:[String] { paths.split(separator:",").map{$0.trimmingCharacters(in:.whitespacesAndNewlines)} }
    var body:some View {
        DisclosureGroup("중대형 프로젝트 · 미션",isExpanded:$expanded) {
            VStack(alignment:.leading,spacing:12) {
                Text("Next.js·TypeScript·TSX·CSS·SQL. 전체 목표를 파일별 작업으로 나누고 준비된 작업부터 검수와 실행을 연결합니다.").font(.caption).foregroundStyle(.secondary)
                if let imported {
                    Text(importName).font(.caption)
                    DisclosureGroup("가져온 계획 원문"){Text(imported).font(.system(size:11,design:.monospaced)).textSelection(.enabled)}
                    Button("가져오기 취소"){self.imported=nil;importName=""}.buttonStyle(.plain)
                } else {
                    Toggle("목표만으로 AI 요구사항 제안",isOn:$objectiveOnly)
                    if !objectiveOnly {
                    TextField("수용 기준 (비우면 현재 요청)",text:$acceptance).textFieldStyle(.roundedBorder)
                    TextField("기존 검증 파일 · 쉼표 구분",text:$tests).textFieldStyle(.roundedBorder)
                    TextField("대상 경로 · 비우면 로컬 검색",text:$paths).textFieldStyle(.roundedBorder)
                    Text("여러 요구사항이나 복잡한 의존 관계는 JSON 명세를 가져올 수 있습니다.").font(.caption).foregroundStyle(.secondary)
                    } else {Text("기존 파일·테스트 목록만 승인 후 모델에 전달합니다. 요구사항 후보를 검토하기 전 실행하지 않습니다.").font(.caption).foregroundStyle(.secondary)}
                }
                Button("요구사항 / 계획 JSON 가져오기") {
                    let panel=NSOpenPanel();panel.canChooseDirectories=false;panel.canChooseFiles=true;panel.allowedContentTypes=[.json]
                    guard panel.runModal() == .OK, let url=panel.url else{return}
                    do {
                        let bytes=try Data(contentsOf:url)
                        guard bytes.count<=512_000,let value=String(data:bytes,encoding:.utf8),(try JSONSerialization.jsonObject(with:bytes)) is Row else{throw CocoaError(.fileReadCorruptFile)}
                        imported=value;importName=url.lastPathComponent
                    } catch {engine.notice="JSON 명세를 읽지 못했습니다."}
                }
                Stepper("동시 작업 상한 \(options.jobs)",value:$options.jobs,in:1...8)
                Stepper("전체 호출 한도 \(options.budget)회",value:$options.budget,in:2...512,step:2)
                Toggle("근거 있는 독립 검수 반려 시 새 수정안 1회",isOn:Binding(get:{options.missionReviewRepair ?? false},set:{options.missionReviewRepair=$0}))
                HStack {
                    Button("Node 24 실행 파일 지정") {
                        let p=NSOpenPanel();p.canChooseFiles=true;p.canChooseDirectories=false
                        if p.runModal() == .OK,let url=p.url,url.lastPathComponent=="node",FileManager.default.isExecutableFile(atPath:url.path){options.missionNodePath=url.path}
                    }
                    if options.missionNodePath != nil {Button("기본값"){options.missionNodePath=nil}.buttonStyle(.plain)}
                }
                Text(options.missionNodePath ?? "기본 PATH의 Node 사용 · Node 24 필요").font(.caption).foregroundStyle(.secondary).lineLimit(2)
                HStack {
                    Button("Codex 실행 파일 지정") {
                        let p=NSOpenPanel();p.canChooseFiles=true;p.canChooseDirectories=false
                        if p.runModal() == .OK,let url=p.url,FileManager.default.isExecutableFile(atPath:url.path){options.missionCodexPath=url.path}
                    }
                    if options.missionCodexPath != nil {Button("기본값"){options.missionCodexPath=nil}.buttonStyle(.plain)}
                }
                Text(options.missionCodexPath ?? "기본 PATH에서 Codex를 찾고 경로 및 해시를 확인합니다.").font(.caption).foregroundStyle(.secondary).lineLimit(2)
                Button("범위 및 계획 확인") {
                    var spec=options
                    if let imported {spec.missionInput=imported}
                    else if objectiveOnly {
                        if let data=try? JSONSerialization.data(withJSONObject:["goal":item.request,"objective":true]) {spec.missionInput=String(decoding:data,as:UTF8.self)}
                    } else {
                        var req:Row=["id":"goal","acceptance":acceptance.isEmpty ? item.request:acceptance,"tests":testNames,"depends_on":[]]
                        if !pathNames.isEmpty {req["paths"]=pathNames}
                        if let data=try? JSONSerialization.data(withJSONObject:["goal":item.request,"requirements":[req]],options:[.sortedKeys]){
                            spec.missionInput=String(decoding:data,as:UTF8.self)
                        }
                    }
                    spec.missionReviewRepair=options.missionReviewRepair ?? false
                    engine.studio(item,action:"mission-prepare",spec:spec)
                }.buttonStyle(.borderedProminent).disabled(imported==nil && testNames.isEmpty && !objectiveOnly)
                Text("범위 확인은 로컬에서만 진행되며 모델 호출은 없습니다.").font(.caption).foregroundStyle(.secondary)
            }.padding(.top,10)
        }.disabled(engine.busy)
    }
}

struct MissionActivePanel: View {
    @ObservedObject var engine:DesktopEngine
    let item:ProjectTask
    @State private var showPlan=false
    @State private var showScope=false
    @State private var retry=""
    @State private var excluded=Set<String>()
    private var data:Row {ProjectTask.decode(item.missionData)}
    private var selectionLocked:Bool {data["selection_locked"] as? Bool ?? false}
    private var plan:Row {data["plan"] as? Row ?? [:]}
    private var progress:Row {data["progress"] as? Row ?? [:]}
    private var steps:[Row] {progress["tasks"] as? [Row] ?? []}
    private var scopeRequirements:[Row] { ((data["scope"] as? Row)?["spec"] as? Row)?["requirements"] as? [Row] ?? [] }
    private var selection:[String:[String]] {
        var result=[String:[String]]()
        for r in scopeRequirements {
            if let id=r["id"] as? String,let paths=r["paths"] as? [String] {
                result[id]=selectionLocked ? paths : paths.filter{!excluded.contains(id+"|"+$0)}
            }
        }
        return result
    }
    private var uncertain:[String] {steps.filter{$0["status"] as? String=="UNCERTAIN"}.compactMap{$0["id"] as? String}}
    private var labels:[String:String] {["MISSION_OBJECTIVE_REVIEW":"목표 검토 대기","MISSION_OBJECTIVE_UNCERTAIN":"목표 계획 미확정","MISSION_OBJECTIVE_UNRESOLVED":"요구사항 확인 필요","MISSION_SCOPE_REVIEW":"범위 검토 대기","MISSION_SCOPE_INCOMPLETE":"범위 확인 필요","MISSION_PLANNED":"계획 완료","RUNNING":"실행 중","PAUSED":"일시 정지","BLOCKED":"검증 또는 작업 보류","UNCERTAIN":"미확정 요청","MISSION_DRAFT_UNCERTAIN":"계획 요청 미확정","PASSED":"통합 검증 완료","INTERRUPTED":"중단","STARTING":"준비 중","MISSION_STALE_SOURCE":"원본 변경 감지","MISSION_INCOMPLETE_SETUP":"미완료 설정","MISSION_ACTIVE_ELSEWHERE":"다른 프로세스에서 실행 중"]}
    private func name(_ s:String)->String {["REVIEWED":"검수 완료","PENDING":"대기","EDITING":"개발 중","REVIEWING":"검수 중","PROPOSED":"수정 제안","UNCERTAIN":"미확정","WAITING_DEPENDENCY":"선행 작업 대기","REVIEW_HELD":"검수 보류","NEEDS_CONTEXT":"문맥 부족","INVALID_PROPOSAL":"제안 오류"][s] ?? s}
    var body:some View {
        VStack(alignment:.leading,spacing:11) {
            HStack {Text("중대형 미션").font(.headline);Spacer();Text(labels[item.status] ?? item.status).font(.caption).foregroundStyle(item.status=="PASSED" ? .green:.secondary)}
            if let planned=data["planning_calls"] as? Int,let budget=data["total_budget"] as? Int {
                let running=progress["calls"] as? Int ?? 0
                Text("전체 호출 \(planned+running) / \(budget) · 계획 \(planned) · 실행 \(running)").font(.caption).foregroundStyle(.secondary)
            }
            if let usage=data["usage"] as? [String:Int] {
                Text("확인된 입력 \(usage["input_tokens"] ?? 0) · 출력 \(usage["output_tokens"] ?? 0) · 미확정 사용량 \(data["usage_missing"] as? Int ?? 0)회").font(.caption).foregroundStyle(.secondary)
            }
            if let unresolved=data["objective_unresolved"] as? [String],!unresolved.isEmpty {
                ForEach(unresolved,id:\.self){Text($0).font(.caption).foregroundStyle(.orange).textSelection(.enabled)}
            }
            if let scope=data["scope"] as? Row,let spec=scope["spec"] as? Row,let requirements=spec["requirements"] as? [Row] {
                DisclosureGroup("확인할 파일 범위",isExpanded:$showScope){
                    ForEach(Array(requirements.enumerated()),id:\.offset){_,r in
                        Text(r["acceptance"] as? String ?? "").font(.caption.bold())
                        ForEach(r["paths"] as? [String] ?? [],id:\.self){path in
                            let key=(r["id"] as? String ?? "")+"|"+path
                            if item.status=="MISSION_SCOPE_REVIEW" && !selectionLocked {
                                Toggle(path,isOn:Binding(get:{!excluded.contains(key)},set:{value in if value{excluded.remove(key)}else{excluded.insert(key)}})).font(.caption.monospaced())
                            } else {Text(path).font(.caption.monospaced()).textSelection(.enabled)}
                        }
                    }
                    Text("선택 범위 최소 전체 호출 \(selection.values.count+2*selection.values.reduce(0){$0+$1.count})회").font(.caption)
                    if selectionLocked {Text("이미 사용한 모델 호출이 있어 승인한 범위는 변경할 수 없습니다.").font(.caption2).foregroundStyle(.secondary)}
                }
            }
            if let planned=plan["tasks"] as? [Row] {
                DisclosureGroup("전체 작업 계획 · \(planned.count)개",isExpanded:$showPlan){
                    ForEach(Array(planned.enumerated()),id:\.offset){_,r in
                        Text((r["id"] as? String ?? "")+" · "+(r["path"] as? String ?? "")).font(.caption.bold())
                        Text(r["goal"] as? String ?? "").font(.caption)
                        if let d=r["depends_on"] as? [String],!d.isEmpty {Text("선행: "+d.joined(separator:", ")).font(.caption2).foregroundStyle(.secondary)}
                    }
                }
            }
            if !steps.isEmpty {
                let done=steps.filter{$0["status"] as? String=="REVIEWED"}.count
                ProgressView(value:Double(done),total:Double(steps.count))
                Text("작업 검수 \(done) / \(steps.count) · 전체 통합 검증은 별도").font(.caption)
                ForEach(Array(steps.enumerated()),id:\.offset){_,r in
                    HStack(alignment:.top){
                        VStack(alignment:.leading,spacing:2){
                            Text(r["id"] as? String ?? "").font(.caption.bold())
                            if let reason=r["reason"] as? String {Text(reason).font(.caption2).foregroundStyle(.secondary)}
                        }
                        Spacer()
                        Text(name(r["status"] as? String ?? "")).font(.caption).foregroundStyle((r["status"] as? String)=="REVIEWED" ? .green:.secondary)
                    }
                }
            }
            if !item.note.isEmpty {Text(item.note).font(.caption).foregroundStyle(.orange).textSelection(.enabled)}
            if engine.activeID==item.id && engine.canStop {Button("안전한 경계에서 일시 정지",role:.destructive){engine.requestStop(item)}}
            if !engine.busy {
                if item.status=="MISSION_OBJECTIVE_REVIEW" {Button("AI 요구사항 후보 작성"){engine.studio(item,action:"mission-objective")}.buttonStyle(.borderedProminent)}
                if item.status=="MISSION_SCOPE_REVIEW" {Button("선택 범위로 AI 작업 계획 작성"){engine.studio(item,action:"mission-draft",missionSelection:selection)}.buttonStyle(.borderedProminent).disabled(selection.values.contains(where:{$0.isEmpty}))}
                if item.status=="MISSION_PLANNED" {Button("전체 미션 실행"){engine.studio(item,action:"mission-start")}.buttonStyle(.borderedProminent)}
                if ["PAUSED","INTERRUPTED","UNCERTAIN","BLOCKED","RUNNING"].contains(item.status) {
                    Button("남은 작업부터 재개"){engine.studio(item,action:"mission-resume")}
                }
                if item.status=="BLOCKED" {Button("입증된 assertion 실패만 복구"){engine.studio(item,action:"mission-repair")}}
                if !uncertain.isEmpty && ["PAUSED","UNCERTAIN","BLOCKED","INTERRUPTED"].contains(item.status){
                    Picker("미확정 작업",selection:$retry){Text("선택").tag("");ForEach(uncertain,id:\.self){Text($0).tag($0)}}
                    Text("이전 호출이 차감됐을 수 있습니다. 한 작업의 새 시도만 승인할 수 있어요.").font(.caption2).foregroundStyle(.secondary)
                    Button("선택한 작업 새 시도"){engine.studio(item,action:"mission-retry",retryTask:retry)}.disabled(retry.isEmpty || !uncertain.contains(retry))
                }
                if data["can_reset"] as? Bool == true {
                    Button("설정 다시 열기"){engine.resetMission(item)}.buttonStyle(.plain)
                }
                Button("마지막 기록 확인"){engine.studio(item,action:"mission-status")}.buttonStyle(.plain)
                if item.status=="PASSED",let folder=data["artifact"] as? String {Button("검증 사본 보기"){NSWorkspace.shared.activateFileViewerSelecting([URL(fileURLWithPath:folder)])}}
            }
            Text("원본 자동 반영 없음 · 실행 증거가 있어야 최종 통과").font(.caption2).foregroundStyle(.secondary)
        }
    }
}
