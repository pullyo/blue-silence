import SwiftUI
import AppKit

struct StudioPanel:View {
    @ObservedObject var engine:DesktopEngine
    let item:ProjectTask
    @ViewState private var options=StudioSpec()
    @ViewState private var names=""
    @ViewState private var expanded=false

    var body:some View {
        if let config=item.studioSpec,config.missionInput != nil {
            MissionActivePanel(engine:engine,item:item)
        } else if let config=item.studioSpec {
            VStack(alignment:.leading,spacing:10) {
                Text("통합 작업 · 개발 \(config.worker)  /  검수 \(config.review)").font(.headline)
                if let planner=config.planner,planner != "off" {Text("AI 작업 분해 · "+planner).font(.caption)}
                Text("동시 작업 최대 \(config.jobs)개 · 모델 호출 한도 \(config.budget)회").foregroundStyle(.secondary)
                if engine.activeID==item.id && engine.canStop {
                    Button("실행 즉시 중단",role:.destructive){engine.requestStop(item)}
                }
                ForEach(Array((item.summary ?? []).enumerated()),id:\.offset){ _,line in
                    Text(line).textSelection(.enabled)
                }
                if let diffs=item.observedDiff,!diffs.isEmpty {
                    DisclosureGroup("변경 내용 보기") {DiffLines(diffs:diffs)}
                }
                if item.status=="ACCEPTED", let folder=item.artifact {
                    Button("검증 사본 위치 보기"){NSWorkspace.shared.activateFileViewerSelecting([URL(fileURLWithPath:folder)])}
                }
                if !engine.busy {
                    HStack {
                        if ["INTERRUPTED","PAUSED"].contains(item.status) {
                            Button("계획 재확인 후 재개"){engine.studio(item,action:"resume")}
                        }
                        if item.status=="ACCEPTED" {
                            Button("원본 반영 범위 검토"){engine.studio(item,action:"apply")}
                        }
                        if item.status != "APPLIED" {
                            Button("사본 상태 확인"){engine.studio(item,action:"status")}
                        }
                        if item.status=="INTERRUPTED" && !FileManager.default.fileExists(atPath:item.directory.appendingPathComponent("flow/flow.json").path) {
                            Button("설정 다시 열기"){engine.resetStudio(item)}
                        }
                    }
                }
            }
        } else {
            VStack(alignment:.leading,spacing:14) {
            MissionSetupPanel(engine:engine,item:item)
            DisclosureGroup("여러 파일 개발 · 통합 검증",isExpanded:$expanded) {
                VStack(alignment:.leading,spacing:12) {
                    Text("Git에 등록된 Python(unittest) 또는 JavaScript·TypeScript(node:test)를 지원합니다. 한 번에 한 실행 환경을 선택하세요.")
                        .foregroundStyle(.secondary)
                    TextField("수정할 경로를 쉼표로 구분 · 비워 두면 자동 추천",text:$names).textFieldStyle(.roundedBorder)
                    Picker("작업 분해",selection:Binding(get:{options.planner ?? "off"},set:{options.planner=$0})){
                        Text("정적 분석").tag("off")
                        Text("AI · 로컬").tag("local")
                        Text("AI · Codex Sol").tag("codex")
                    }.pickerStyle(.segmented)
                    if let planner=options.planner,planner != "off" {
                        Text("요청과 후보 경로·기호 목록을 승인한 뒤 모델이 파일별 목표와 순서를 제안합니다. 계획 호출도 한도에 포함됩니다.").font(.caption)
                    }
                    Stepper("동시 작업 상한  \(options.jobs)",value:$options.jobs,in:1...8)
                    Stepper("전체 모델 호출 한도  \(options.budget)회",value:$options.budget,in:1...100)
                    HStack {
                        Picker("개발",selection:$options.worker){Text("Codex Sol").tag("codex");Text("로컬 code").tag("local")}
                        Picker("검수",selection:$options.review){Text("Codex Sol").tag("codex");Text("로컬 reasoning").tag("local")}
                    }
                    if options.worker=="local" {
                        Toggle("테스트 실패 파일만 Codex Sol로 상향 제안",isOn:Binding(get:{options.stepUp ?? false},set:{options.stepUp=$0}))
                        Text("실패 원인이 분명한 파일만 전환하며 외부 전송 전 승인을 받습니다.").font(.caption)
                    }
                    if options.worker=="local" || options.review=="local" || options.planner=="local" {
                        Button("신뢰하는 로컬 모델 설정 폴더 선택"){
                            let panel=NSOpenPanel()
                            panel.canChooseDirectories=true;panel.canChooseFiles=false
                            if panel.runModal() == .OK,let path=panel.url?.path {options.profile=path}
                        }
                        Text(options.profile.isEmpty ? "설정된 블루씰 CLI 상태 폴더가 필요합니다." : options.profile).font(.caption)
                    }
                    Toggle("동일 코드와 테스트의 이전 실패 기록 참고",isOn:$options.memory)
                    Button("통합 실행 계획 확인") {
                        if options.worker != "local" {options.stepUp=nil}
                        options.files=names.split(separator:",").map{ $0.trimmingCharacters(in:.whitespacesAndNewlines) }
                        engine.studio(item,action:"run",spec:options)
                    }.buttonStyle(.borderedProminent)
                    Text("각 모델 입력, 사본 생성, 테스트 및 원본 반영은 별도로 승인합니다.").font(.caption)
                }.padding(.top,10)
            }.disabled(engine.busy)
            }
        }
    }
}

struct DiffLines:View {
    let diffs:[String]
    var body:some View {
        VStack(alignment:.leading,spacing:8) {
            ForEach(Array(diffs.enumerated()),id:\.offset){ _,diff in
                let lines=diff.split(separator:"\n",omittingEmptySubsequences:false)
                ForEach(Array(lines.enumerated()),id:\.offset){ _,line in
                    Text(String(line)).foregroundStyle(line.hasPrefix("+") ? Color.green : line.hasPrefix("-") ? Color.red : Color.primary)
                }
            }
        }.font(.system(size:13,design:.monospaced)).textSelection(.enabled).frame(maxWidth:.infinity,alignment:.leading)
    }
}

struct StudioApproval:View {
    @ObservedObject var engine:DesktopEngine
    let prompt:StudioPrompt
    var warning:String {
        switch prompt.stage {
        case "mission_scope":return "추천 또는 지정된 파일 범위를 확인합니다. 승인만으로 코드를 보내지 않습니다."
        case "mission_plan":return "전체 요구사항, 의존 관계와 호출 한도를 확인합니다. 각 외부 전송은 별도 승인합니다."
        case "mission_send":return "아래 정확한 입력을 기존 ChatGPT 로그인으로 OpenAI Codex에 전송합니다. 비공개 정보 여부를 확인하세요."
        case "mission_node":return "모델 호출 전에 선택된 Node 실행 파일의 버전을 확인합니다. 공식 설치 파일만 승인하세요."
        case "mission_executable":return "공식 Codex 실행 파일의 경로와 해시를 확인합니다. 신뢰하지 않는 실행 파일에는 권한을 주지 마세요."
        case "mission_test":return "검증용 사본에서 프로젝트 테스트와 빌드를 현재 사용자 권한으로 실행합니다. 신뢰하는 프로젝트만 승인하세요."
        case "apply":return "아래 변경을 원본 파일에 직접 기록합니다. Git 커밋은 생성하지 않습니다."
        case "test":return "이 프로젝트의 테스트 코드가 현재 사용자 권한으로 실행됩니다. OS 격리 없이 실행해도 안전한 경우에만 승인하세요."
        case "send_upgrade":return "로컬 개발 결과가 테스트에 실패했습니다. 아래 파일과 진단을 OpenAI Codex로 전송합니다."
        case "send_workers","send_review","send_planner":
            let role=prompt.stage=="send_planner" ? "planner" : prompt.stage=="send_workers" ? "worker":"review"
            let models=ProjectTask.decode(Data(prompt.content.utf8))["models"] as? Row
            return models?[role] as? String == "codex" ? "아래 요청과 코드를 OpenAI Codex로 전송합니다." : "등록한 로컬 모델에서 아래 입력을 처리합니다."
        case "accept":return "검증한 사본만 채택합니다. 원본은 유지됩니다."
        case "plan":return "작업 범위와 호출 한도를 검토하세요. 외부 전송은 다음 단계에서 승인합니다."
        default:return "변경 내용을 별도 사본에 기록합니다."
        }
    }
    var body:some View {
        VStack(alignment:.leading,spacing:14) {
            Text(prompt.title).font(.title2.bold())
            Text(warning).foregroundStyle(.orange)
            ScrollView {
                if !prompt.planLines.isEmpty {
                    VStack(alignment:.leading,spacing:8){
                        Text("파일별 작업 순서").font(.headline)
                        ForEach(prompt.planLines,id:\.self){line in Text(line).textSelection(.enabled)}
                        Divider()
                        Text("실행 계획 원문").font(.headline)
                    }.frame(maxWidth:.infinity,alignment:.leading)
                }
                if !prompt.diff.isEmpty {DiffLines(diffs:prompt.diff)}
                Text(prompt.content).font(.system(size:12,design:.monospaced)).textSelection(.enabled).frame(maxWidth:.infinity,alignment:.leading)
            }
            HStack {
                Button(prompt.stage=="apply" ? "반영하지 않기":"거절하고 멈추기"){engine.answerStudio(false,promptID:prompt.id)}
                Spacer()
                Button(prompt.stage=="apply" ? "원본 변경 승인":"이번 단계 승인"){engine.answerStudio(true,promptID:prompt.id)}.buttonStyle(.borderedProminent)
            }
        }.padding(22).frame(width:720,height:520).interactiveDismissDisabled()
    }
}

struct UsagePanel:View {
    let tasks:[ProjectTask]
    @AppStorage("rateRegular") private var regular=""
    @AppStorage("rateCache") private var cache=""
    @AppStorage("rateOut") private var out=""
    @AppStorage("attention") private var attention=true
    var body:some View {
        let usage=UsageSummary(tasks.flatMap(\.usageRows))
        DisclosureGroup("프로젝트 사용량 · 알림") {
            VStack(alignment:.leading,spacing:8) {
                Text("작업 \(tasks.count)건 · 기록이 있는 호출만 합산")
                if usage.count>0 {
                    Text("입력 \(usage.input) · 캐시 포함 \(usage.cached)\n출력 \(usage.output)")
                } else {Text("확인된 토큰 기록 없음")}
                Text("100만 토큰당 단가 (USD)")
                TextField("일반 입력",text:$regular)
                TextField("캐시 입력",text:$cache)
                TextField("출력",text:$out)
                if let a=Double(regular),let b=Double(cache),let c=Double(out),
                   let cost=usage.price(input:a,cached:b,output:c) {
                    Text(String(format:"기록 기준 추정 $%.4f",cost))
                }
                Toggle("백그라운드에서 Dock 알림",isOn:$attention)
            }.font(.caption).textFieldStyle(.roundedBorder).padding(.vertical,10)
        }.padding(.bottom,10)
    }
}
