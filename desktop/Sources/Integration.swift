import SwiftUI
import Foundation
import AppKit

typealias Row = [String: Any]
enum JobMode: String, CaseIterable { case plan = "계획 미리보기", codex = "Codex Sol" }

// Static CLI plan only: a missing edge is NOT proof of runtime independence.
struct AssignmentGraph {
    struct Card: Identifiable {
        let id: String
        let file: String
        let dependencies: [String]
    }
    let cards: [Card]
    let waves: [[Card]]
    let valid: Bool
    init(_ rows: [Row]) {
        let parsed = rows.compactMap { row -> Card? in
            guard let id = row["card_id"] as? String, !id.isEmpty,
                  let files = row["write_scope"] as? [String], files.count == 1,
                  let deps = row["depends_on"] as? [String] else { return nil }
            return Card(id:id,file:files[0],dependencies:deps)
        }
        cards = parsed
        let ids = Set(parsed.map(\.id))
        guard parsed.count == rows.count, !parsed.isEmpty, ids.count == parsed.count,
              Set(parsed.map(\.file)).count == parsed.count,
              parsed.allSatisfy({ Set($0.dependencies).isSubset(of:ids) && !$0.dependencies.contains($0.id) }) else {
            waves = []; valid = false; return
        }
        var done = Set<String>(), result = [[Card]]()
        while done.count < parsed.count {
            let next = parsed.filter { !done.contains($0.id) && Set($0.dependencies).isSubset(of:done) }
            if next.isEmpty { waves=[]; valid=false; return }
            result.append(next); done.formUnion(next.map(\.id))
        }
        waves = result; valid = true
    }
    var suggested: [String] { valid ? Array((waves.first ?? []).prefix(2)).map(\.file) : [] }
}
struct WorkEvent: Codable, Identifiable {
    var id = UUID()
    var date = Date()
    var title: String
    var status: String
}

struct ProjectTask: Identifiable, Codable {
    var id = UUID()
    var text: String
    var root: URL
    var directory: URL
    var mode: String
    var cliPath: String?
    var events: [WorkEvent]?
    var previewData: Data?
    var jobData: Data?
    var previousJobs: [Data]?
    var files: [String] = []
    var independent = false
    var function = ""
    var note = ""
    var project: String { root.lastPathComponent }
    var preview: Row { Self.decode(previewData) }
    var job: Row { Self.decode(jobData) }
    var plan: Row { job["plan"] as? Row ?? [:] }
    var receipt: Row { job["receipt"] as? Row ?? [:] }
    var tests: Row { job["test_receipt"] as? Row ?? [:] }
    var proof: Row { plan["codex_sol"] as? Row ?? [:] }
    var cards: [Row] { preview["cards"] as? [Row] ?? [] }
    var graph: AssignmentGraph { AssignmentGraph(cards) }
    var changes: [Row] { plan["changes"] as? [Row] ?? [] }
    var status: String { job["status"] as? String ?? preview["status"] as? String ?? "NEW" }
    var jobID: String? { job["id"] as? String }
    var snapshot: String? { preview["snapshot_sha256"] as? String }
    var availableFiles: [String] { cards.compactMap { ($0["write_scope"] as? [String])?.first } }
    var review: String { (proof["review"] as? Row)?["verdict"] as? String ?? "없음" }
    static func decode(_ data: Data?) -> Row {
        guard let data, let object = try? JSONSerialization.jsonObject(with: data) as? Row else { return [:] }
        return object
    }
}

@MainActor final class DesktopEngine: ObservableObject {
    @Published private(set) var tasks: [ProjectTask] = []
    @Published private(set) var busy = false
    @Published private(set) var operation = ""
    @Published private(set) var activeID: UUID?
    @Published private(set) var transfer: String?
    @Published var notice = ""
    @Published private(set) var cliSelection: URL?
    private var process: Process?
    private var writer: FileHandle?
    private var timer: Timer?
    private let home = FileManager.default.homeDirectoryForCurrentUser
    private let storageOverride: URL?
    private var storage: URL {
        storageOverride ?? home.appendingPathComponent("Library/Application Support/Blue Silence Desktop", isDirectory: true)
    }
    private var index: URL { storage.appendingPathComponent("tasks.json") }
    private var defaultCLI: URL {
        let repository = Bundle.main.bundleURL.deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent()
        let choices = [repository.appendingPathComponent("blusil"),
                       home.appendingPathComponent("Projects/blue-silence/blusil"),
                       home.appendingPathComponent(".local/bin/blusil"),
                       URL(fileURLWithPath:"/opt/homebrew/bin/blusil"),
                       URL(fileURLWithPath:"/usr/local/bin/blusil")]
        return choices.first(where: { FileManager.default.isExecutableFile(atPath:$0.path) }) ?? choices[0]
    }
    var executable: URL { cliSelection ?? defaultCLI }
    func chooseCLI(_ url: URL) {
        guard !busy, url.lastPathComponent == "blusil", FileManager.default.isExecutableFile(atPath:url.path) else {
            notice = "실행 가능한 blusil 파일을 선택하세요."; return
        }
        cliSelection = url
        if storageOverride == nil { UserDefaults.standard.set(url.path,forKey:"BlueSilenceCLIPath") }
    }

    private var path: String { "\(home.path)/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin" }
    init(storageOverride: URL? = nil) {
        self.storageOverride = storageOverride
        if storageOverride == nil, let path = UserDefaults.standard.string(forKey:"BlueSilenceCLIPath"),
           FileManager.default.isExecutableFile(atPath:path) { cliSelection = URL(fileURLWithPath:path) }
        if let bytes = try? Data(contentsOf: index),
           let saved = try? JSONDecoder().decode([ProjectTask].self, from: bytes) { tasks = saved }
    }
    private func persist() {
        do {
            try FileManager.default.createDirectory(at: storage, withIntermediateDirectories: true,
                                                    attributes: [.posixPermissions: 0o700])
            let bytes = try JSONEncoder().encode(tasks)
            try bytes.write(to: index, options: .atomic)
            try FileManager.default.setAttributes([.posixPermissions: 0o600], ofItemAtPath: index.path)
        } catch { notice = "작업 기록 저장 실패: \(error.localizedDescription)" }
    }
    private func update(_ id: UUID, _ change: (inout ProjectTask) -> Void) {
        guard let i = tasks.firstIndex(where: { $0.id == id }) else { return }
        change(&tasks[i]); persist()
    }
    func newRequest(root: URL, text: String, mode: JobMode) {
        guard !busy else { return }
        do {
            let fm = FileManager.default
            let directory = storage.appendingPathComponent("jobs/\(UUID().uuidString)", isDirectory: true)
            // Never create artifacts in a selected source tree.
            let canonical = root.resolvingSymlinksInPath().standardizedFileURL
            guard canonical.path != "/", !directory.resolvingSymlinksInPath().path.hasPrefix(canonical.path + "/"), directory.path != canonical.path else {
                notice = "작업 사본을 원본 폴더 밖에 만들 수 있도록 프로젝트를 선택해 주세요."; return
            }
            try fm.createDirectory(at: directory.appendingPathComponent("copies"), withIntermediateDirectories: true,
                                    attributes: [.posixPermissions: 0o700])
            let task = ProjectTask(text: text, root: canonical, directory: directory, mode: mode.rawValue, cliPath: executable.path)
            tasks.append(task); persist()
            run(task, action: "plan", args: ["project","plan",canonical.path,"--request",text,"--heuristic"])
        } catch { notice = error.localizedDescription }
    }
    func suggestAssignments(_ id: UUID) {
        guard !busy else { return }
        update(id) { task in
            guard task.jobID == nil else { return }
            task.files = task.graph.suggested
            task.independent = false
        }
    }
    private func event(_ id: UUID, _ title: String, _ status: String) {
        update(id) { $0.events = ($0.events ?? []) + [WorkEvent(title:title,status:status)] }
    }
    func toggleFile(_ id: UUID, _ file: String) {
        guard !busy else { return }
        update(id) { t in
            guard t.jobID == nil, t.availableFiles.contains(file) else { return }
            if t.files.contains(file) { t.files.removeAll { $0 == file } }
            else if t.files.count < 2 { t.files.append(file) }
            if t.files.count != 2 { t.independent = false }
        }
    }
    func setIndependent(_ id: UUID, _ value: Bool) { guard !busy else { return }; update(id) { $0.independent = value && $0.files.count == 2 } }
    func setFunction(_ id: UUID, _ value: String) { guard !busy else { return }; update(id) { $0.function = String(value.prefix(100)) } }
    func propose(_ t: ProjectTask) {
        guard !busy, t.mode == JobMode.codex.rawValue, t.status == "PROPOSED",
              t.jobID == nil, !t.files.isEmpty, t.files.count <= 2,
              Set(t.files).isSubset(of: Set(t.availableFiles)), let snapshot = t.snapshot else { return }
        var args = ["project","parallel-plan",t.root.path,"--output-dir",t.directory.appendingPathComponent("copies").path,"--request",t.text,"--snapshot",snapshot]
        for file in t.files { args += ["--file",file] }
        if t.files.count == 1 && !t.function.isEmpty { args += ["--function",t.function] }
        if t.independent && t.files.count == 2 { args += ["--independent"] }
        run(t, action: "proposal", args: args, requiresTransfer: true)
    }
    func decideTransfer(_ yes: Bool) {
        guard transfer != nil, process?.isRunning == true, let writer else { return }
        transfer = nil
        do {
            try writer.write(contentsOf: Data((yes ? "YES\n" : "NO\n").utf8))
            try writer.close()
            self.writer = nil
            operation = yes ? "Codex 작업·독립 검수 중" : "전송 취소 중"
            if let id = activeID { event(id, "외부 모델 전송", yes ? "승인" : "거절") }
        } catch { self.writer = nil; notice = "전송 응답 실패. 재전송하지 않습니다." }
    }
    func perform(_ t: ProjectTask, action: String) {
        guard !busy, let job = t.jobID else { return }
        let status = t.status
        var args = ["project",action,job]
        switch action {
        case "edit-run":
            guard status == "WAITING_APPROVAL", let token = t.job["approval"] as? String else { return }
            args += ["--approval",token]
        case "test-run":
            guard status == "VERIFIED_COPY", let token = t.job["test_approval"] as? String else { return }
            args += ["--approval",token,"--trust-project-code"]
        case "edit-pause","edit-cancel":
            guard ["WAITING_APPROVAL","VERIFIED_COPY","PAUSED_BEFORE_EDIT","PAUSED_BEFORE_TEST"].contains(status) else { return }
        case "edit-resume":
            guard ["PAUSED_BEFORE_EDIT","PAUSED_BEFORE_TEST"].contains(status) else { return }
        case "edit-status": break
        default: return
        }
        run(t, action: action, args: args)
    }
    func repair(_ t: ProjectTask, request: String) {
        guard !busy, t.status == "TESTS_FAILED", let id = t.jobID,
              !request.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty,
              !t.changes.isEmpty, t.changes.count == 1, let path = t.changes.first?["path"] as? String else { return }
        run(t, action: "repair", args: ["project","repair-plan",id,"--file",path,"--request",request,"--codex-sol"], requiresTransfer: true)
    }
    // Register the exact selected model in this job's private CLI state only.
    // New public CLI builds require a profile; older compatible builds have
    // no models command and their fixed Codex transport is unchanged.
    private func prepareCodexProfile(cli: URL, state: URL) throws {
        func invoke(_ executable:URL,_ args:[String]) throws -> (Int32,String) {
            let proc=Process(), output=Pipe()
            proc.executableURL=executable; proc.arguments=args
            proc.currentDirectoryURL=cli.deletingLastPathComponent()
            proc.environment=["PATH":path,"HOME":home.path,"LANG":"en_US.UTF-8","PYTHONDONTWRITEBYTECODE":"1"]
            proc.standardInput=FileHandle.nullDevice
            proc.standardOutput=output; proc.standardError=output
            try proc.run()
            let data=output.fileHandleForReading.readDataToEndOfFile()
            proc.waitUntilExit()
            return (proc.terminationStatus,String(decoding:data.prefix(32768),as:UTF8.self))
        }
        let help=try invoke(cli,["--help"])
        guard help.0==0 else { throw NSError(domain:"CLI 기능 확인 실패",code:1) }
        if !help.1.contains("models ") {
            // The older version already enforces its fixed GPT-6.2-Sol
            // transport and exact per-request consent; this is not a fallback model.
            guard help.1.contains("project ") else { throw NSError(domain:"지원하지 않는 CLI",code:2) }
            return
        }
        let executable=path.split(separator:":").map { URL(fileURLWithPath:String($0)).appendingPathComponent("codex") }
            .first { FileManager.default.isExecutableFile(atPath:$0.path) }
        guard let executable else { throw NSError(domain:"공식 Codex CLI를 설치하고 로그인해 주세요",code:3) }
        let repository=cli.resolvingSymlinksInPath().deletingLastPathComponent()
        guard FileManager.default.fileExists(atPath:repository.appendingPathComponent("ownerchef/setup_wizard.py").path) else {
            throw NSError(domain:"저장소의 blusil 실행 파일을 선택해 주세요",code:4)
        }
        // Use the backend's own validated, atomic settings API; never write
        // the marker/schema by hand or touch the user's global CLI profile.
        let script="""
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from ownerchef import setup_wizard as setup
state=sys.argv[2]
current=setup.load_settings(state)
if current is None:
    settings={"schema":setup.SCHEMA,"language":"ko","models":{r:{"backend":"disabled"} for r in setup.ROLES},"workspace":None,"project_policy":"approved-copy","network_enabled":False,"automatic_api_fallback":False}
    setup.save_settings(state,settings,expected=None)
else:
    row=current["models"]["code"]
    if row.get("backend") not in ("disabled","codex-sol") or current["project_policy"]!="approved-copy":
        raise ValueError("Existing isolated profile differs; refusing to replace it")
"""
        let initialized=try invoke(URL(fileURLWithPath:"/usr/bin/env"),["python3","-B","-c",script,repository.path,state.path])
        guard initialized.0==0 else { throw NSError(domain:"격리 모델 설정 실패: "+String(initialized.1.suffix(350)),code:5) }
        let registered=try invoke(cli,["--state",state.path,"models","connect-codex","--executable",executable.path,"--model","gpt-6.2-sol","--activate"])
        guard registered.0==0 else { throw NSError(domain:"Codex 명시적 등록 실패: "+String(registered.1.suffix(350)),code:6) }
        let result=ProjectTask.decode(Data(registered.1.utf8))
        guard result["execution_authority"] as? Bool == false, result["automatic_api_fallback"] as? Bool == false,
              result["model"] as? String == "gpt-6.2-sol" else {
            throw NSError(domain:"Codex 프로필 확인 실패",code:7)
        }
    }
    // A live CLI request owns its own state. Never poll edit-status during execution:
    // the CLI deliberately blocks unreceipted RUNNING jobs. Transfer consent is
    // emitted by the same CLI process; no second request or automatic YES.
    private func run(_ t: ProjectTask, action: String, args: [String], requiresTransfer: Bool = false) {
        let cli = t.cliPath.map { URL(fileURLWithPath:$0) } ?? defaultCLI
        guard !busy, FileManager.default.isExecutableFile(atPath: cli.path) else { notice = "Blue Silence CLI를 확인해 주세요."; return }
        let fm = FileManager.default
        let capture = t.directory.appendingPathComponent("capture-\(UUID().uuidString)",isDirectory: true)
        do {
            if action == "proposal" || action == "repair" {
                try prepareCodexProfile(cli:cli,state:t.directory.appendingPathComponent("state"))
            }
            try fm.createDirectory(at: capture, withIntermediateDirectories: false, attributes: [.posixPermissions: 0o700])
            let out = capture.appendingPathComponent("stdout")
            let err = capture.appendingPathComponent("stderr")
            guard fm.createFile(atPath: out.path, contents: nil, attributes: [.posixPermissions: 0o600]),
                  fm.createFile(atPath: err.path, contents: nil, attributes: [.posixPermissions: 0o600]) else { throw CocoaError(.fileWriteUnknown) }
            let stdout = try FileHandle(forWritingTo: out), stderr = try FileHandle(forWritingTo: err)
            let p = Process(), input = Pipe()
            p.executableURL = cli
            p.arguments = ["--state",t.directory.appendingPathComponent("state").path] + args
            p.currentDirectoryURL = cli.deletingLastPathComponent()
            p.environment = ["PATH":path,"HOME":home.path,"LANG":"en_US.UTF-8","PYTHONDONTWRITEBYTECODE":"1"]
            p.standardOutput = stdout; p.standardError = stderr; p.standardInput = input
            try p.run()
            process = p; busy = true; activeID = t.id; operation = action == "plan" ? "프로젝트 분석 중" : requiresTransfer ? "전송 범위 확인 중" : "CLI 검증 중"
            event(t.id, action, "시작")
            writer = requiresTransfer ? input.fileHandleForWriting : nil
            if !requiresTransfer { try? input.fileHandleForWriting.close() }
            timer = Timer.scheduledTimer(withTimeInterval: 0.2, repeats: true) { [weak self] _ in
                Task { @MainActor in
                    guard let self, self.process === p else { return }
                    if p.isRunning {
                        if requiresTransfer, self.writer != nil, self.transfer == nil {
                            let info = try? FileManager.default.attributesOfItem(atPath: err.path)
                            let size = (info?[.size] as? NSNumber)?.intValue ?? 0
                            if size > 128_000 {
                                // Decline an uninspectable consent preview; never send.
                                try? self.writer?.write(contentsOf: Data("NO\n".utf8))
                                try? self.writer?.close(); self.writer = nil
                                self.notice = "전송 미리보기 한도 초과: 전송 차단"
                            } else if let raw = try? Data(contentsOf: err),
                                      let rendered = String(data: raw, encoding: .utf8),
                                      rendered.hasPrefix("External transfer to OpenAI via Codex CLI"),
                                      rendered.hasSuffix("Type YES: ") {
                                self.transfer = String(rendered.dropLast("Type YES: ".count))
                                self.operation = "전송 승인 대기"
                                self.event(t.id, "전송 범위", "승인 대기")
                            }
                        }
                        return
                    }
                    self.timer?.invalidate(); self.timer = nil
                    try? stdout.close(); try? stderr.close(); try? self.writer?.close()
                    self.writer = nil; self.process = nil; self.transfer = nil
                    let data = try? Data(contentsOf: out)
                    let result = ProjectTask.decode(data)
                    let error = (try? String(contentsOf: err, encoding: .utf8)) ?? ""
                    self.update(t.id) { task in
                        if let status = result["status"] as? String {
                            if action == "plan" {
                                task.previewData = data; task.files = task.mode == JobMode.codex.rawValue && status == "PROPOSED" ? task.graph.suggested : []; task.independent = false
                            } else if result["id"] is String {
                                if action == "repair", let old = task.jobData {
                                    task.previousJobs = (task.previousJobs ?? []) + [old]
                                }; task.jobData = data
                            }
                            task.events = (task.events ?? []) + [WorkEvent(title:action,status:status)]
                            task.note = status == "CANCELLED" && result["id"] == nil ? "전송하지 않았습니다." : ""
                        } else {
                            // Never call a CLI failure a success or silently re-run a request.
                            let last = error.split(separator: "\n").last.map(String.init) ?? ""
                            task.events = (task.events ?? []) + [WorkEvent(title:action,status:"CLI 오류")]
                            task.note = "CLI 종료 \(p.terminationStatus) · " + String(last.prefix(600))
                        }
                    }
                    self.busy = false; self.activeID = nil; self.operation = ""
                    try? FileManager.default.removeItem(at: capture)
                }
            }
        } catch {
            notice = "CLI 시작 실패: \(error.localizedDescription)"
            try? fm.removeItem(at: capture)
        }
    }
}

// Read-only, selected-project file browser. CLI enforces tracked paths and
// the reviewed snapshot; no shell evaluation, direct edits, or model calls.
enum ProjectReader {
    static func read(cli: URL, arguments: [String]) -> Row {
        let home = FileManager.default.homeDirectoryForCurrentUser
        guard FileManager.default.isExecutableFile(atPath:cli.path) else { return ["error":"CLI 없음"] }
        let state=FileManager.default.temporaryDirectory.appendingPathComponent("blusil-read-"+UUID().uuidString)
        let p=Process(), pipe=Pipe(), error=Pipe()
        p.executableURL=cli
        p.arguments=["--state",state.path,"project"] + arguments
        p.environment=["PATH":home.path+"/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin","HOME":home.path,"PYTHONDONTWRITEBYTECODE":"1","LANG":"en_US.UTF-8"]
        p.currentDirectoryURL=cli.deletingLastPathComponent()
        p.standardOutput=pipe; p.standardError=error; p.standardInput=FileHandle.nullDevice
        do {
            try p.run()
            // CLI map/read output is bounded; stderr is separately drained to avoid pipe deadlock.
            let errTask=Task.detached { error.fileHandleForReading.readDataToEndOfFile() }
            let data=pipe.fileHandleForReading.readDataToEndOfFile()
            p.waitUntilExit()
            errTask.cancel()
            if p.terminationStatus != 0 { return ["error":"읽기 실패 (CLI \(p.terminationStatus)). 원본 변경 또는 파일 범위를 확인해 주세요."] }
            guard data.count < 256_000 else { return ["error":"읽기 결과 한도 초과"] }
            return ProjectTask.decode(data)
        } catch { return ["error":error.localizedDescription] }
    }
}

struct ProjectFilesView: View {
    let root: URL
    let cli: URL
    @Environment(\.dismiss) var dismiss
    @State private var map: Row = [:]
    @State private var selected: String?
    @State private var excerpt: Row = [:]
    @State private var loading = false
    @State private var filter = ""
    @State private var line = 1
    private var entries: [Row] { map["entries"] as? [Row] ?? [] }
    var body: some View {
        VStack(alignment:.leading, spacing:14) {
            HStack {
                Image(systemName:"folder").font(.title3)
                Text(root.lastPathComponent).font(.headline)
                Spacer()
                Text("추적 파일 · 읽기 전용").font(.caption).foregroundStyle(.secondary)
                Button("닫기") { dismiss() }
            }
            HStack(alignment:.top,spacing:14) {
                VStack(alignment:.leading,spacing:8) {
                    TextField("파일 검색",text:$filter).textFieldStyle(.roundedBorder)
                    if let error = map["error"] as? String { Text(error).font(.caption).foregroundStyle(.orange) }
                    ScrollView {
                        ForEach(Array(entries.filter { filter.isEmpty || ($0["path"] as? String ?? "").localizedCaseInsensitiveContains(filter) }.enumerated()),id:\.offset) { _,entry in
                            if let path=entry["path"] as? String {
                                Button { selected=path; line=1; loadExcerpt(path,1) } label: {
                                    HStack { Image(systemName:"doc.text"); Text(path).lineLimit(1); Spacer() }.font(.system(size:12)).padding(7)
                                        .background(selected==path ? Color.accentColor.opacity(0.13) : .clear,in:RoundedRectangle(cornerRadius:6))
                                }.buttonStyle(.plain).disabled(loading)
                            }
                        }
                    }
                    if let omitted=map["omitted"] as? Int, omitted>0 { Text("최대 40개 인덱스 · 생략 \(omitted)개").font(.caption).foregroundStyle(.secondary) }
                }.frame(width:200)
                Divider()
                VStack(alignment:.leading,spacing:10) {
                    if let selected {
                        HStack {
                            Text(selected).font(.system(size:13,weight:.medium,design:.monospaced))
                            Spacer()
                            Button("이전") { line=max(1,line-20); loadExcerpt(selected,line) }.disabled(loading || line<=1)
                            Button("다음") { line+=20; loadExcerpt(selected,line) }.disabled(loading || line + 20 > (entries.first(where:{ $0["path"] as? String == selected })?["lines"] as? Int ?? 0))
                        }
                    }
                    if loading { ProgressView().controlSize(.small) }
                    if let e=excerpt["error"] as? String { Text(e).foregroundStyle(.orange).font(.caption) }
                    else if !excerpt.isEmpty {
                        ScrollView {
                            Text(excerpt["text"] as? String ?? excerpt["content"] as? String ?? ProjectFilesView.pretty(excerpt))
                                .font(.system(size:12,design:.monospaced)).textSelection(.enabled)
                                .frame(maxWidth:.infinity,alignment:.leading)
                        }
                        if excerpt["truncated"] as? Bool == true { Text("표시 한도에 도달했습니다. 다음 행 범위를 선택하세요.").font(.caption).foregroundStyle(.secondary) }
                    } else { Text("파일을 선택해 내용을 확인하세요.").foregroundStyle(.secondary).font(.callout) }
                    Spacer()
                }
            }
        }.padding(22).frame(width:850,height:550).task { loadMap() }
    }
    static func pretty(_ row:Row)->String {
        guard let bytes=try? JSONSerialization.data(withJSONObject:row,options:[.prettyPrinted,.sortedKeys,.withoutEscapingSlashes]) else { return "" }
        return String(decoding:bytes,as:UTF8.self)
    }
    func loadMap() {
        loading=true
        Task {
            let cli=cli,path=root.path
            let result=await Task.detached { ProjectReader.read(cli:cli,arguments:["map",path,"--limit","40"]) }.value
            map=result; loading=false
        }
    }
    func loadExcerpt(_ path:String,_ first:Int) {
        guard let snapshot=map["snapshot_sha256"] as? String,
              let count=entries.first(where:{ $0["path"] as? String == path })?["lines"] as? Int else{return}
        guard first <= count else { excerpt=["error":"빈 파일 또는 마지막 행입니다."]; return }
        let last=min(count,first+19)
        loading=true; excerpt=[:]
        Task {
            let cli=cli,root=root
            let result=await Task.detached { ProjectReader.read(cli:cli,arguments:["read",root.path,path,String(first),String(last),"--snapshot",snapshot]) }.value
            excerpt=result;loading=false
        }
    }
}
