import SwiftUI
import AppKit
import Foundation

private let canvas = Color(red: 0.054, green: 0.058, blue: 0.068)
private let panel = Color(red: 0.093, green: 0.098, blue: 0.110)
private let accent = Color(red: 0.23, green: 0.39, blue: 0.96)

@main struct BlueSilenceApp: App {
    var body: some Scene {
        Window("Blue Silence Studio",id:"workspace") {
            HomeView()
                .frame(minWidth: 820, minHeight: 540)
                .preferredColorScheme(.dark)
        }
        .windowStyle(.titleBar)
        .windowToolbarStyle(.unifiedCompact)
        .defaultSize(width: 1240, height: 760)
    }
}

struct HomeView: View {
    @ViewState private var draft = ""
    @ViewState private var project: URL?
    @StateObject private var engine = DesktopEngine()
    @ViewState private var mode: JobMode = .plan
    @ViewState private var taskSearch = ""
    @ViewState private var showFiles = false
    @ViewState private var reviewed = Set<String>()
    private var requests: [ProjectTask] { engine.tasks.filter{$0.session == thread} }
    @ViewState private var thread:UUID?
    @ViewState private var drafts:[UUID?:String]=[:]
    private var runningHere:Bool { busy && engine.activeID == current?.id }

    private var busy: Bool { engine.busy }
    @ViewState private var notice = ""
    @FocusState private var inputFocused: Bool
    @ViewState private var showProjects = true
    @ViewState private var showInspector = true
    @ViewState private var selectedRequest: UUID?
    @ViewState private var approval: PendingApproval?
    @ViewState private var repairText = ""
    @ViewState private var repairTask: ProjectTask?
    private var current: ProjectTask? { requests.first(where: { $0.id == selectedRequest }) ?? requests.last }
    struct PendingApproval: Identifiable {
        let id = UUID()
        let task: ProjectTask
        let action: String
        var title: String { action == "test-run" ? "신뢰하는 프로젝트 테스트 실행" : "검토한 변경안의 사본 생성" }
        var detail: String { action == "test-run" ? "OS 격리는 확인되지 않았습니다. 이 프로젝트의 테스트 코드 실행을 신뢰할 때만 승인하세요." : "원본은 변경하지 않고 검토한 수정안의 사본만 생성합니다." }
    }

    private var canSend: Bool {
        project != nil && !draft.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
    }

    var body: some View {
        ZStack {
            canvas.ignoresSafeArea()
            HStack(spacing: 0) {
                if showProjects {
                    projectSidebar.frame(width: 208)
                    Rectangle().fill(.white.opacity(0.07)).frame(width: 1)
                }
                VStack(spacing: 0) {
                HStack(spacing: 10) {
                    Button { withAnimation(.easeInOut(duration: 0.18)) { showProjects.toggle() } } label: {
                        Image(systemName: "sidebar.left").font(.system(size: 15, weight: .medium))
                    }.buttonStyle(.plain).foregroundStyle(.secondary)
                    .help(showProjects ? "프로젝트 메뉴 숨기기" : "프로젝트 메뉴 보기")
                    Spacer()
                    if !requests.isEmpty {
                        MascotMotion(attentive: !draft.isEmpty || inputFocused, busy: busy)
                            .frame(width: 72, height: 52)
                        Text(runningHere ? engine.operation : current.map { statusName($0.status) } ?? "대기")
                            .font(.caption).foregroundStyle(.secondary)
                        Button { openSession(nil) } label: {
                            Image(systemName: "square.and.pencil")
                        }.buttonStyle(.plain).disabled(busy)
                        .help("새 요청")
                    }
                    Button { withAnimation(.easeInOut(duration: 0.18)) { showInspector.toggle() } } label: {
                        Image(systemName: "sidebar.right").font(.system(size: 15, weight: .medium))
                    }.buttonStyle(.plain).foregroundStyle(.secondary)
                    .help(showInspector ? "검증 메뉴 숨기기" : "검증 메뉴 보기")
                }.padding(.top, 16).padding(.horizontal, 20)
                if requests.isEmpty {
                    Spacer(minLength: 10)
                    VStack(spacing: 0) {
                        MascotMotion(attentive: inputFocused || !draft.isEmpty, busy: busy)
                            .frame(width: 310, height: 226)
                        Text("Blue Silence")
                            .font(.system(size: 30, weight: .semibold))
                            .tracking(-0.95)
                            .foregroundStyle(.white)
                            .padding(.top, -29)
                            .padding(.bottom, 29)
                        composer
                    }.padding(.horizontal, 32)
                    Spacer(minLength: 65)
                } else {
                    ScrollViewReader { proxy in
                        ScrollView {
                            VStack(alignment: .leading, spacing: 24) {
                                ForEach(requests) { item in
                                    VStack(alignment: .leading, spacing: 10) {
                                        HStack {
                                            Spacer()
                                            Text(item.text)
                                                .padding(13)
                                                .background(Color.white.opacity(0.08), in: RoundedRectangle(cornerRadius: 16))
                                        }
                                        taskCard(item)
                                    }.id(item.id)
                                }
                            }.frame(maxWidth: 780).padding(26).frame(maxWidth: .infinity)
                        }.onChange(of: requests.count) { _, _ in
                            if let id = requests.last?.id { withAnimation(.easeOut(duration: 0.2)) { proxy.scrollTo(id, anchor: .bottom) } }
                        }.onChange(of: selectedRequest) { _, id in
                            if let id { withAnimation(.easeOut(duration: 0.2)) { proxy.scrollTo(id, anchor: .center) } }
                        }
                    }
                    composer.padding(.horizontal, 32).padding(.bottom, 22)
                }
                if !notice.isEmpty || !engine.notice.isEmpty { Text(notice.isEmpty ? engine.notice : notice).font(.caption).foregroundStyle(.secondary).padding(.bottom, 12) }
                }.frame(maxWidth: .infinity, maxHeight: .infinity)
                if showInspector {
                    Rectangle().fill(.white.opacity(0.07)).frame(width: 1)
                    inspectorSidebar.frame(width: 236)
                }
            }
        }
        .sheet(isPresented: Binding(get: { engine.transfer != nil }, set: { v in if !v { engine.decideTransfer(false) } })) {
            VStack(alignment: .leading, spacing: 16) {
                Text("Codex에 전송할 실제 내용").font(.title3.weight(.semibold))
                Text("선택 파일과 요청이 OpenAI로 전송됩니다. 아래 내용을 확인하세요.").font(.callout).foregroundStyle(.secondary)
                ScrollView { Text(engine.transfer ?? "").font(.system(size: 12, design: .monospaced)).textSelection(.enabled).frame(maxWidth: .infinity, alignment: .leading) }
                HStack {
                    Spacer()
                    Button("전송하지 않기") { engine.decideTransfer(false) }
                    Button("전송 및 모델 호출 승인") { engine.decideTransfer(true) }.buttonStyle(.borderedProminent)
                }
            }.padding(24).frame(width: 700,height: 500).interactiveDismissDisabled()
        }
        .sheet(item:Binding(get:{engine.prompt},set:{_ in })) { prompt in
            StudioApproval(engine:engine,prompt:prompt)
        }
        .sheet(isPresented:$showFiles) {
            if let project { ProjectFilesView(root:project,cli:current?.cliPath.map { URL(fileURLWithPath:$0) } ?? engine.executable) }
        }
        .alert(item: $approval) { item in
            Alert(title: Text(item.title), message: Text(item.detail),
                  primaryButton: .default(Text("승인")) { engine.perform(item.task, action: item.action) }, secondaryButton: .cancel())
        }
        .sheet(isPresented: Binding(get: { repairTask != nil }, set: { if !$0 { repairTask = nil } })) {
            VStack(alignment: .leading, spacing: 12) {
                Text("복구 요청").font(.headline)
                TextField("수정 목표", text: $repairText)
                HStack { Spacer(); Button("취소") { repairTask = nil }; Button("전송 범위 검토") {
                    if let item = repairTask { repairTask = nil; engine.repair(item, request: repairText) }
                }.buttonStyle(.borderedProminent) }
            }.padding(20).frame(width: 460)
        }
    }

    private var sessionList:[ProjectTask] {
        var seen=Set<UUID>()
        return engine.tasks.reversed().filter { item in
            (taskSearch.isEmpty || item.text.localizedCaseInsensitiveContains(taskSearch) ||
                item.root.path.localizedCaseInsensitiveContains(taskSearch)) && seen.insert(item.session).inserted
        }
    }
    private func openSession(_ item:ProjectTask?) {
        let newThread = item?.session
        if thread != newThread {
            drafts[thread]=draft; draft=drafts[newThread] ?? ""
        }
        thread=newThread
        selectedRequest=item?.id
        if let item { project=item.root;mode=JobMode(rawValue:item.mode) ?? .plan }
        notice=""
        inputFocused=true
    }
    private var history:some View {
        VStack(alignment:.leading,spacing:12) {
            Button {openSession(nil)} label:{ Label("새 대화",systemImage:"plus.bubble") }
            TextField("대화 및 프로젝트 검색",text:$taskSearch).textFieldStyle(.roundedBorder)
            if engine.tasks.contains(where:{$0.queued==true}) {
                Text("분석 대기  \(engine.tasks.filter{$0.queued==true}.count)건").foregroundStyle(.secondary)
            }
            if let item=engine.tasks.first(where:{$0.id==engine.activeID}) {
                Button {openSession(item)} label:{Label(engine.operation,systemImage:"waveform.path.ecg").lineLimit(1)}
            }
            ScrollView {
                LazyVStack(alignment:.leading,spacing:6) {
                    ForEach(sessionList) { item in
                        Button {openSession(item)} label:{
                            VStack(alignment:.leading,spacing:5) {
                                Text(item.project).font(.caption).foregroundStyle(.secondary)
                                Text(item.text).lineLimit(2).multilineTextAlignment(.leading)
                                Text(statusName(item.status)).font(.caption).foregroundStyle(.secondary)
                            }.frame(maxWidth:.infinity,alignment:.leading).padding(9)
                             .background(thread==item.session ? accent.opacity(0.22) : .clear,in:RoundedRectangle(cornerRadius:8))
                        }.buttonStyle(.plain).help(item.root.path)
                    }
                }
            }
        }.padding(.top,16)
    }
    private var projectSidebar: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack(spacing: 8) {
                ZStack {
                    Circle().stroke(accent, lineWidth: 2).frame(width: 20, height: 20)
                    Circle().fill(.white).frame(width: 4, height: 4)
                }
                Text("Blue Silence").font(.system(size: 14, weight: .semibold))
            }.padding(.bottom, 32)
            Text("프로젝트").font(.system(size: 11, weight: .medium)).foregroundStyle(.secondary).padding(.bottom, 9)
            Button(action: chooseProject) {
                HStack(spacing: 8) {
                    Image(systemName: "folder").font(.system(size: 14))
                    Text(project?.lastPathComponent ?? "프로젝트 선택").lineLimit(1)
                    Spacer(minLength: 0)
                    Image(systemName: "plus").font(.system(size: 10, weight: .medium)).foregroundStyle(.secondary)
                }.font(.system(size: 13)).padding(.horizontal, 9).padding(.vertical, 9)
                  .frame(maxWidth: .infinity, alignment: .leading)
                  .background(.white.opacity(0.055), in: RoundedRectangle(cornerRadius: 7))
            }.buttonStyle(.plain).help("프로젝트 폴더 선택")
            if project != nil {
                Button { showFiles = true } label: {
                    HStack(spacing:8) { Image(systemName:"doc.text.magnifyingglass"); Text("파일 탐색"); Spacer() }.font(.system(size:12)).padding(9)
                }.buttonStyle(.plain).disabled(busy).padding(.top,4)
            }
            history
            Spacer()
            HStack(spacing: 6) {
                Circle().fill(Color.secondary).frame(width: 6, height: 6)
                Text(mode.rawValue).font(.system(size: 11)).foregroundStyle(.secondary)
                Spacer()
                Button { chooseCLI() } label: { Image(systemName:"gearshape").font(.system(size:13)) }.buttonStyle(.plain).help("CLI 실행 파일 설정").disabled(busy)
            }
        }.padding(.horizontal, 15).padding(.vertical, 20)
            .frame(maxHeight: .infinity, alignment: .topLeading)
            .background(Color(red: 0.075, green: 0.079, blue: 0.089))
    }

    private var inspectorSidebar: some View {
        ScrollView {
        VStack(alignment: .leading, spacing: 0) {
            Text("작업 현황").font(.system(size: 15, weight: .semibold)).padding(.bottom, 23)
            HStack(spacing: 7) {
                Circle().fill(runningHere ? accent : Color.secondary.opacity(0.7)).frame(width: 7, height: 7)
                Text(runningHere ? engine.operation : current.map { statusName($0.status) } ?? "작업 대기 중")
                    .font(.system(size: 13, weight: .medium))
            }.padding(.bottom, 23)
            Text("에이전트").font(.system(size: 11, weight: .medium)).foregroundStyle(.secondary).padding(.bottom, 12)
            if let current,let spec=current.studioSpec {
                statusRow("person.2","개발 / 검수",spec.worker+" / "+spec.review)
                if runningHere {
                    ForEach(engine.live.keys.sorted(),id:\.self) {key in
                        statusRow("waveform",key,engine.live[key] ?? "")
                    }
                }
                if let tokens=current.tokens {
                    statusRow("chart.bar","입력 / 출력","\(tokens["input_tokens"] ?? 0) / \(tokens["output_tokens"] ?? 0)")
                }
                ForEach(Array((current.summary ?? []).enumerated()),id:\.offset){_,line in
                    Text(line).font(.caption).padding(.bottom,6)
                }
            } else {
            statusRow("person.crop.circle", "실행 모델", current?.proof["model"] as? String ?? (current?.plan["proposal_source"] as? String == "explicit_literal" ? "오프라인 지정 수정" : "미호출"))
            if let current {
                let workerCards = current.proof["cards"] as? [Row] ?? []
                if workerCards.isEmpty {
                    statusRow("person.2", "작업자", current.proof.isEmpty && current.jobID != nil ? "모델 작업 없음" : current.files.isEmpty ? "할당 대기" : "\(current.files.count)개 후보")
                } else {
                    ForEach(Array(workerCards.enumerated()), id: \.offset) { _, card in
                        let attempts = card["attempts"] as? [Row] ?? []
                        let usage = attempts.compactMap { ($0["receipt"] as? Row)?["usage"] as? Row }
                        let input = usage.compactMap { $0["input_tokens"] as? Int }.reduce(0,+)
                        let output = usage.compactMap { $0["output_tokens"] as? Int }.reduce(0,+)
                        statusRow("person.2", card["path"] as? String ?? "작업자", usage.isEmpty ? "시도 \(attempts.count)회 · 사용량 없음" : "\(input) 입력 · \(output) 출력")
                    }
                }
            } else {
                statusRow("person.2", "작업자", "대기")
            }
            Rectangle().fill(.white.opacity(0.07)).frame(height: 1).padding(.vertical, 12)
            Text("검증 과정").font(.system(size: 11, weight: .medium)).foregroundStyle(.secondary).padding(.bottom, 13)
            statusRow("list.bullet.rectangle", "작업 계획", current.map { statusName($0.preview["status"] as? String ?? "NEW") } ?? "대기")
            statusRow("chevron.left.forwardslash.chevron.right", "코드 사본", current?.receipt["original_preserved"] as? Bool == true ? "원본 보존 확인" : "미생성")
            statusRow("checkmark.shield", "독립 검수", current?.review ?? "없음")
            statusRow("terminal", "실행 증거", current?.tests["reported_tests"].map { "\($0)개 기록" } ?? "없음")
            if let current, current.graph.valid {
                DisclosureGroup("작업 관계도") {
                    VStack(alignment:.leading, spacing:8) {
                        ForEach(Array(current.graph.waves.enumerated()), id:\.offset) { index, wave in
                            HStack(alignment:.top,spacing:7) {
                                Text("\(index+1)").font(.system(size:10,weight:.semibold)).foregroundStyle(.secondary)
                                VStack(alignment:.leading,spacing:5) {
                                    ForEach(wave) { c in
                                        HStack(spacing:5) {
                                            Image(systemName:current.files.contains(c.file) ? "circle.fill" : "circle").font(.system(size:7)).foregroundStyle(current.files.contains(c.file) ? accent : .secondary)
                                            Text(c.file).font(.system(size:12,design:.monospaced)).lineLimit(2).help(c.file)
                                        }
                                    }
                                }
                            }
                        }
                    }.padding(.vertical,7)
                }.font(.caption).padding(.bottom,12)
            }
            }
            if let current, let events = current.events, !events.isEmpty {
                DisclosureGroup("실제 진행 기록") {
                    ForEach(events.reversed()) { event in
                        VStack(alignment:.leading,spacing:3) {
                            Text(eventName(event.title) + " · " + statusName(event.status)).font(.system(size:12))
                            Text(event.date,style:.time).font(.system(size:12)).foregroundStyle(.secondary)
                        }.frame(maxWidth:.infinity,alignment:.leading).padding(.vertical,4)
                    }
                }.font(.caption).padding(.bottom,10)
            }
            if let current, let usage = current.proof["review"] as? Row,
               let receipt = usage["receipt"] as? Row, let tokens = receipt["usage"] as? Row {
                statusRow("chart.bar.xaxis", "독립 검수 사용량", "\(tokens["input_tokens"] as? Int ?? 0) 입력 · \(tokens["output_tokens"] as? Int ?? 0) 출력")
            }
            if let current, let schedule = current.proof["schedule"] as? String {
                statusRow("arrow.triangle.branch", "작업 방식", schedule == "parallel" ? "병렬" : "순차")
            }
            if let project {UsagePanel(tasks:engine.tasks.filter{$0.root.path==project.path})}
            Text("신뢰하는 프로젝트에서만 테스트를 실행하세요. OS 격리는 제공되지 않습니다.")
                .foregroundStyle(.secondary).font(.system(size: 11)).lineSpacing(3)
        }.padding(.horizontal, 17).padding(.vertical, 20)
        }.frame(maxHeight: .infinity, alignment: .topLeading)
            .background(Color(red: 0.075, green: 0.079, blue: 0.089))
    }

    private func statusRow(_ icon: String, _ title: String, _ detail: String) -> some View {
        HStack(alignment: .top, spacing: 9) {
            Image(systemName: icon).font(.system(size: 13)).foregroundStyle(.secondary).frame(width: 18)
            VStack(alignment: .leading, spacing: 4) {
                Text(title).font(.system(size: 12, weight: .medium))
                Text(detail).font(.system(size: 11)).foregroundStyle(.secondary)
            }
            Spacer(minLength: 0)
        }.padding(.bottom, 17)
    }

    private var composer: some View {
        VStack(alignment: .leading, spacing: 8) {
            if let project {
                Text(project.path).font(.caption).lineLimit(1).truncationMode(.middle).help(project.path)
                if !requests.isEmpty {Text("앞선 요청을 포함해 새 계획을 만듭니다.").font(.caption).foregroundStyle(.secondary)}
            } else { Text("먼저 Git 프로젝트 폴더를 선택하세요.").font(.callout) }
            ZStack(alignment: .topLeading) {
                if draft.isEmpty {
                    Text(busy ? "다음 분석 요청을 대기열에 추가하세요" : "작업을 입력하세요")
                        .foregroundStyle(Color.white.opacity(0.42))
                         .font(.system(size: 15))
                        .padding(.top, 5).padding(.leading, 5)
                        .allowsHitTesting(false)
                }
                TextEditor(text: $draft)
                    .font(.system(size: 15))
                    .scrollContentBackground(.hidden)
                    .background(.clear)
                    .focused($inputFocused)
                    .frame(minHeight: 37, maxHeight: 46)
                    .accessibilityLabel("작업 요청")
            }
            HStack(spacing: 13) {
                Menu {
                    ForEach(JobMode.allCases, id: \.rawValue) { model in
                        Button { mode = model } label: {
                            if mode == model { Label(model.rawValue, systemImage: "checkmark") }
                            else { Text(model.rawValue) }
                        }
                    }
                } label: { chip(mode.rawValue, icon: "list.bullet.indent") }
                .menuStyle(.borderlessButton).fixedSize().disabled(busy)
                Spacer(minLength: 10)
                Button { chooseProject() } label: {
                    chip(project?.lastPathComponent ?? "프로젝트 선택", icon: "folder")
                }.buttonStyle(.plain).help("프로젝트 폴더 선택")
                Button { submit() } label: {
                    Image(systemName: "arrow.up")
                        .font(.system(size: 16, weight: .semibold))
                        .foregroundStyle(.white)
                         .frame(width: 31, height: 31)
                        .background(canSend ? accent : Color.white.opacity(0.07), in: Circle())
                }.buttonStyle(.plain).disabled(!canSend)
                .keyboardShortcut(.return, modifiers: .command)
                .help("작업 범위 확인 (⌘↩)")
                .accessibilityLabel("작업 요청 보내기")
            }
        }
         .padding(.horizontal, 14).padding(.vertical, 11)
        .background(panel, in: RoundedRectangle(cornerRadius: 15))
        .overlay { RoundedRectangle(cornerRadius: 15).strokeBorder(Color.white.opacity(0.13), lineWidth: 1).allowsHitTesting(false) }
        .frame(maxWidth: 660)
    }

    private func chip(_ label: String, icon: String, tint: Color = Color.white.opacity(0.68)) -> some View {
        HStack(spacing: 6) {
            Image(systemName: icon).font(.system(size: 12)).foregroundStyle(tint)
            Text(label).font(.system(size: 13)).lineLimit(1)
            Image(systemName: "chevron.down").font(.system(size: 9, weight: .semibold)).foregroundStyle(.secondary)
        } .padding(.horizontal, 5).padding(.vertical, 5)
            .foregroundStyle(Color.white.opacity(0.73))
    }

    private func chooseCLI() {
        let open = NSOpenPanel()
        open.canChooseDirectories = false; open.canChooseFiles = true
        open.allowsMultipleSelection = false; open.prompt = "blusil 선택"
        open.directoryURL = engine.executable.deletingLastPathComponent()
        if open.runModal() == .OK, let url = open.url { engine.chooseCLI(url) }
    }
    private func chooseProject() {
        let open = NSOpenPanel()
        open.canChooseDirectories = true
        open.canChooseFiles = false
        open.allowsMultipleSelection = false
        open.prompt = "선택"
        if open.runModal() == .OK { openSession(nil); project = open.url?.resolvingSymlinksInPath().standardizedFileURL }
    }

    private func submit() {
        guard let project, canSend else { return }
        let request = draft.trimmingCharacters(in: .whitespacesAndNewlines)
        guard request.utf8.count <= 1500 else { notice = "요청은 1,500바이트 이하로 입력해 주세요."; return }
        let parent=requests.last
        notice=""
        guard let id=engine.newRequest(root:project,text:request,mode:mode,parent:parent) else {return}
        drafts[thread]=nil
        selectedRequest=id
        thread=engine.tasks.first(where:{$0.id==id})?.session
        draft = ""; notice = ""
    }
    private func eventName(_ name:String) -> String {
        ["plan":"계획 분석","proposal":"수정안 요청","edit-run":"사본 생성","test-run":"테스트","edit-status":"상태 확인","edit-pause":"일시 정지","edit-resume":"재개","edit-cancel":"취소","repair":"복구"][name] ?? name
    }
    private func statusName(_ status: String) -> String {
        ["MISSION_SCOPE_REVIEW":"미션 범위 검토","MISSION_SCOPE_INCOMPLETE":"미션 범위 확인 필요","MISSION_PLANNED":"미션 계획 완료","MISSION_DRAFT_UNCERTAIN":"미션 계획 미확정","UNCERTAIN":"호출 미확정","PASSED":"미션 통합 검증 완료","RUNNING":"실행 중","STARTING":"실행 상태 확인 중","PAUSED":"승인 보류","INTERRUPTED":"중단됨","ACCEPTED":"사본 채택 · 원본 미반영","COPY_CHANGED":"사본 변경 감지","APPLIED":"원본 반영 완료","SUITE_MISMATCH":"테스트 목록 불일치","HOLD":"근거 확인 필요","EXHAUSTED":"재시도 소진","BUDGET":"호출 한도 도달","QUEUED":"분석 대기","NEW":"대기", "PROPOSED":"계획 검토", "WAITING_APPROVAL":"수정안 승인 대기", "VERIFIED_COPY":"사본 검증 완료", "TESTS_PASSED":"사본 테스트 통과 · 원본 미반영", "TESTS_FAILED":"테스트 실패", "TESTS_UNVERIFIED":"테스트 미확정", "BLOCKED":"보류", "CANCELLED":"취소", "PAUSED_BEFORE_EDIT":"일시 정지", "PAUSED_BEFORE_TEST":"일시 정지", "CLARIFY":"추가 정보 필요", "NO_MATCH":"관련 파일 없음", "DEFERRED":"검토 보류"][status] ?? status
    }

    @ViewBuilder private func taskCard(_ t: ProjectTask) -> some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack {
                Image(systemName: "list.bullet.rectangle")
                Text(statusName(t.status)).fontWeight(.semibold)
                Spacer()
                Text(t.project).foregroundStyle(.secondary)
            }.font(.system(size: 13))
            if engine.activeID == t.id && busy {
                HStack {
                    ProgressView().controlSize(.small); Text(engine.operation).font(.caption)
                    if t.studioSpec==nil && engine.canStop {
                        Button("호출 즉시 중단",role:.destructive){engine.requestStop(t)}
                    }
                }
            }
            if !t.note.isEmpty { Text(t.note).font(.caption).foregroundStyle(.orange).textSelection(.enabled) }
            if t.queued == true {
                Button("분석 대기 취소"){engine.cancelQueued(t.id)}
                if !busy {Button("분석 시작"){engine.drain(t.id)}}
            }
            if t.jobID==nil && t.queued != true && t.status != "CANCELLED" {
                StudioPanel(engine:engine,item:t)
            }
            if t.studioSpec==nil && t.status=="PROPOSED" && t.mode==JobMode.plan.rawValue {
                Button("이 계획으로 진행"){engine.enableExecution(t.id)}.buttonStyle(.borderedProminent).disabled(busy)
                Text("파일을 선택하고 전송 내용을 승인하기 전까지 모델을 호출하지 않습니다.").font(.caption)
            }
            if t.studioSpec==nil,let question = t.preview["question"] as? String { Text(question).font(.callout) }
            if !t.cards.isEmpty && t.jobID == nil && t.studioSpec == nil {
                HStack {
                    Text("제안된 작업 범위").font(.system(size: 12, weight: .medium)).foregroundStyle(.secondary)
                    Spacer()
                    if t.mode == JobMode.codex.rawValue {
                        Button("자동 추천") { engine.suggestAssignments(t.id) }.font(.caption).disabled(busy || !t.graph.valid)
                    }
                }
                if t.mode == JobMode.codex.rawValue {
                    Text(t.graph.valid ? "정적 의존성 기준으로 첫 단계 최대 2개를 추천했어요. 나머지는 별도 검토가 필요합니다." : "의존성 관계 확인이 필요해 자동 추천하지 않았어요.").font(.caption).foregroundStyle(.secondary)
                }
                ForEach(Array(t.cards.enumerated()), id: \.offset) { _, card in
                    if let file = (card["write_scope"] as? [String])?.first {
                        HStack(alignment: .top, spacing: 8) {
                            if t.mode == JobMode.codex.rawValue {
                                Button { engine.toggleFile(t.id, file) } label: { Image(systemName: t.files.contains(file) ? "checkmark.circle.fill" : "circle") }.buttonStyle(.plain).disabled(busy)
                            }
                            VStack(alignment: .leading, spacing: 4) {
                                Text(file).font(.system(size: 13, weight: .medium, design: .monospaced))
                                if let deps = card["depends_on"] as? [String], !deps.isEmpty { Text("선행: " + deps.map { id in t.graph.cards.first(where: { $0.id == id })?.file ?? id }.joined(separator: ", ")).font(.caption).foregroundStyle(.secondary) }
                                if let scope = card["scope"] as? Row { Text("범위: " + String(describing: scope["name"] ?? "지정 함수")).font(.caption).foregroundStyle(.secondary) }
                            }
                            Spacer()
                            Text("미확정").font(.caption).foregroundStyle(.secondary)
                        }
                    }
                }
                if t.mode == JobMode.codex.rawValue {
                    if t.files.count == 1 {
                        TextField("함수 이름 (필요한 경우)", text: Binding(get: { t.function }, set: { engine.setFunction(t.id, $0) })).textFieldStyle(.roundedBorder).disabled(busy)
                    }
                    if t.files.count == 2 {
                        Toggle("두 변경이 서로 독립적임을 확인", isOn: Binding(get: { t.independent }, set: { engine.setIndependent(t.id, $0) })).toggleStyle(.checkbox).disabled(busy)
                    }
                    Button("Codex 전송 범위 검토") { engine.propose(t) }.buttonStyle(.borderedProminent).disabled(busy || t.files.isEmpty || t.status != "PROPOSED")
                    Text("최대 2개 파일. 소스와 요청을 검토한 뒤 전송 승인합니다.").font(.caption).foregroundStyle(.secondary)
                }
            }
            if !t.changes.isEmpty {
                Text("변경안").font(.system(size: 12, weight: .medium)).foregroundStyle(.secondary)
                ForEach(Array(t.changes.enumerated()), id: \.offset) { _, change in
                    DisclosureGroup(change["path"] as? String ?? "파일") {
                        VStack(alignment: .leading, spacing: 6) {
                            Text("수정 전").foregroundStyle(.red).font(.caption)
                            Text(change["before"] as? String ?? "").font(.system(size: 12, design: .monospaced)).textSelection(.enabled)
                            Text("수정 후").foregroundStyle(.green).font(.caption)
                            Text(change["after"] as? String ?? "").font(.system(size: 12, design: .monospaced)).textSelection(.enabled)
                        }.frame(maxWidth: .infinity, alignment: .leading).padding(8)
                    }.font(.caption)
                }
                Text("독립 검수: " + (t.review == "없음" ? "미실행" : t.review)).font(.caption).foregroundStyle(.secondary)
            }
            if !t.receipt.isEmpty {
                Text("원본 보존: " + (t.receipt["original_preserved"] as? Bool == true ? "확인" : "미확정")).font(.caption)
                if let path = t.receipt["artifact"] as? String {
                    Button("검증된 사본 폴더 열기") { NSWorkspace.shared.activateFileViewerSelecting([URL(fileURLWithPath: path)]) }.buttonStyle(.borderless)
                }
                if let hash = t.receipt["manifest_sha256"] as? String {
                    Text("사본 SHA-256: " + hash).font(.system(size: 10, design: .monospaced)).textSelection(.enabled).foregroundStyle(.secondary)
                }
            }
            if !t.tests.isEmpty {
                Text("실제 테스트 · 통과 \(t.tests["passed"] as? Int ?? 0) / \(t.tests["reported_tests"] as? Int ?? 0)").font(.system(size: 13, weight: .medium))
                if let log = t.tests["output_tail"] as? String { DisclosureGroup("실행 로그") { Text(log).font(.system(size: 11, design: .monospaced)).textSelection(.enabled) }.font(.caption) }
            }
            if let reason = t.job["reason"] as? String { Text(reason).font(.caption).foregroundStyle(.orange) }
            if t.jobID != nil {
                if t.status == "WAITING_APPROVAL", let seal=t.job["plan_sha256"] as? String {
                    Toggle("위 변경안을 확인했습니다.",isOn:Binding(get:{reviewed.contains(seal)},set:{if $0 { reviewed.insert(seal) } else { reviewed.remove(seal) }}))
                        .toggleStyle(.checkbox).font(.caption).disabled(busy)
                }
                HStack {
                    if t.status == "WAITING_APPROVAL" {
                        Button("사본 생성 승인") { approval = PendingApproval(task:t,action:"edit-run") }.buttonStyle(.borderedProminent)
                            .disabled(!reviewed.contains(t.job["plan_sha256"] as? String ?? ""))
                    }
                    if t.status == "VERIFIED_COPY" {
                        Button("테스트 승인") { approval = PendingApproval(task:t,action:"test-run") }.buttonStyle(.borderedProminent)
                    }
                    if ["WAITING_APPROVAL","VERIFIED_COPY"].contains(t.status) {
                        Button("일시 정지") { engine.perform(t,action:"edit-pause") }
                        Button("취소") { engine.perform(t,action:"edit-cancel") }
                    }
                    if ["PAUSED_BEFORE_EDIT","PAUSED_BEFORE_TEST"].contains(t.status) {
                        Button("재개") { engine.perform(t,action:"edit-resume") }
                    }
                    Button("상태 재확인") { engine.perform(t,action:"edit-status") }
                }.disabled(busy).font(.caption)
                if t.status == "TESTS_FAILED" && t.changes.count == 1 {
                    Button("실패한 수정안 복구 요청") { repairTask = t; repairText = "실패 원인을 수정해 주세요." }.disabled(busy)
                }
            }
        }.padding(15).frame(maxWidth: .infinity, alignment: .leading).background(panel, in: RoundedRectangle(cornerRadius: 12))
    }
}

// Three masked layers from the approved watercolor original; no redraw.
struct MascotMotion: View {
    let attentive: Bool
    let busy: Bool
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @Environment(\.scenePhase) private var scenePhase
    private static let resting = Bundle.main.url(forResource: "Mascot", withExtension: "png").flatMap { NSImage(contentsOf: $0) }

    var body: some View {
        TimelineView(.animation(minimumInterval: 1.0 / 24, paused: reduceMotion || scenePhase != .active)) { timeline in
            Canvas { context, size in
                guard let rest = Self.resting else { return }
                let w = min(size.width, size.height * 2)
                let h = w / 2
                let rect = CGRect(x: (size.width - w) / 2, y: (size.height - h) / 2, width: w, height: h)
                let unit = w / 1774
                let moving = !reduceMotion && scenePhase == .active
                let time = moving ? timeline.date.timeIntervalSinceReferenceDate : 0
                let period = busy ? 1.65 : attentive ? 2.65 : 3.8
                let phase = 2 * Double.pi * time / period
                let wave = moving ? sin(phase) : 0
                let bodyY = CGFloat(wave) * (busy ? 26 : attentive ? 19 : 16) * unit
                let stretch = 1 + CGFloat(wave) * (busy ? 0.027 : 0.014)
                let source = context.resolve(Image(nsImage: rest))
                // Boundaries sit between the separated mittens and body.
                let left = polygon([(0,590),(421,590),(426,620),(439,640),(450,660),(475,670),(484,680),(492,690),(501,700),(506,720),(510,887),(0,887)], rect)
                let right = polygon([(1774,610),(1320,610),(1310,640),(1300,660),(1280,670),(1261,680),(1250,690),(1241,700),(1233,720),(1220,740),(1215,887),(1774,887)], rect)
                var cut = Path()
                cut.addRect(rect); cut.addPath(left); cut.addPath(right)
                var bodyCtx = context
                bodyCtx.translateBy(x: rect.midX, y: rect.midY + bodyY)
                bodyCtx.scaleBy(x: 2 - stretch, y: stretch)
                bodyCtx.translateBy(x: -rect.midX, y: -rect.midY)
                bodyCtx.clip(to: cut, style: FillStyle(eoFill: true))
                bodyCtx.draw(source, in: rect)

                for (index, mask) in [left, right].enumerated() {
                    var hand = context
                    let sign: CGFloat = index == 0 ? -1 : 1
                    let flutter = moving ? sin(phase + Double(index) * 1.25 + 0.8) : 0
                    let separation: CGFloat = moving ? 12 : 0
                    hand.translateBy(x: sign * (separation + CGFloat(flutter) * 5) * unit,
                                     y: bodyY * 0.72 + CGFloat(flutter) * (busy ? 26 : 17) * unit)
                    hand.clip(to: mask)
                    hand.draw(source, in: rect)
                }
            }
        }
        .accessibilityLabel(busy ? "블루씰 프로젝트 분석 중" : attentive ? "블루씰 요청을 듣는 중" : "블루씰 손그림 마스코트")
        .allowsHitTesting(false)
    }
    private func polygon(_ points: [(CGFloat, CGFloat)], _ rect: CGRect) -> Path {
        Path { p in
            for (i, xy) in points.enumerated() {
                let pt = CGPoint(x: rect.minX + xy.0 / 1774 * rect.width,
                                 y: rect.minY + xy.1 / 887 * rect.height)
                if i == 0 { p.move(to: pt) } else { p.addLine(to: pt) }
            }
            p.closeSubpath()
        }
    }
}
