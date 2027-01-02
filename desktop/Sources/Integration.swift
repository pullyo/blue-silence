import SwiftUI
import Foundation
import AppKit
typealias ViewState<Value> = SwiftUI.State<Value>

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
    var studioSpec:StudioSpec?
    var missionData:Data?
    var studioStatus:String?
    var candidate:String?
    var summary:[String]?
    var tokens:[String:Int]?
    var artifact:String?
    var observedDiff:[String]?
    mutating func refreshSummary() {
        let checkpoint=directory.appendingPathComponent("flow/flow.json")
        let row=Self.decode(try? Data(contentsOf:checkpoint))
        guard let contract=row["contract"] as? Row else {return}
        var lines=["동시 작업 상한 \(contract["concurrency"] as? Int ?? 0) · 호출 예약 \(row["calls"] as? Int ?? 0) / \(contract["budget"] as? Int ?? 0)"]
        for batch in row["batches"] as? [[String]] ?? [] {lines.append("배정  "+batch.joined(separator:", "))}
        for proof in row["proofs"] as? [Row] ?? [] {
            let count="\(proof["passed"] as? Int ?? 0) / \(proof["reported_tests"] as? Int ?? 0)"
            lines.append((proof["node_cases"] as? Int).map{"Node 테스트 파일 통과 "+count+" · 검사 \($0)건"} ?? "테스트 통과 "+count)
        }
        for route in row["routes"] as? [Row] ?? [] where route["role"] as? String=="worker" {
            lines.append("개발 \(route["attempt"] as? Int ?? 1)차 · \(route["profile"] as? String ?? "-") × \(route["count"] as? Int ?? 0)")
        }
        for review in row["reviews"] as? [Row] ?? [] {lines.append("검수  "+(review["verdict"] as? String ?? "미확인")+"  "+(review["reason"] as? String ?? ""))}
        summary=lines
        tokens=row["usage"] as? [String:Int]
        artifact=row["artifact"] as? String
    }
    var threadID:UUID?
    var parentID:UUID?
    var revision:Int?
    var queued:Bool?
    var context:String?
    var session:UUID {threadID ?? id}
    var request:String {context.map { $0 + " / 추가 요청 " + text } ?? text}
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
    var status: String { queued == true ? "QUEUED" : studioStatus ?? job["status"] as? String ?? preview["status"] as? String ?? "NEW" }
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
    @Published private(set) var prompt:StudioPrompt?
    @Published private(set) var live=[String:String]()
    @Published private(set) var canStop=false
    private var stopFile:URL?
    private var process: Process?
    private var writer: FileHandle?
    private var timer: Timer?
    private let home = FileManager.default.homeDirectoryForCurrentUser
    private let storageOverride: URL?
    private var storage: URL {
        storageOverride ?? home.appendingPathComponent("Library/Application Support/Blue Silence Mission Preview", isDirectory: true)
    }
    private var index: URL { storage.appendingPathComponent("tasks.json") }
    private var defaultCLI: URL {
        let repository = Bundle.main.bundleURL.deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent()
        let choices = [Bundle.main.resourceURL!.appendingPathComponent("Engine/blusil"),repository.appendingPathComponent("blusil"),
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
        reload()
    }
    func reload() {
        do { tasks = try readIndex() }
        catch { notice = "기록을 읽지 못해 저장을 보류했습니다. 기존 파일은 유지됩니다." }
    }
    private func readIndex() throws -> [ProjectTask] {
        guard FileManager.default.fileExists(atPath:index.path) else { return [] }
        let rows = try JSONDecoder().decode([ProjectTask].self,from:Data(contentsOf:index))
        guard Set(rows.map(\.id)).count == rows.count else { throw CocoaError(.fileReadCorruptFile) }
        return rows
    }
    // Lock a stable sibling, not the inode replaced by atomic writes.
    @discardableResult private func commit(_ task: ProjectTask, expected: Int?) -> Bool {
        do {
            try FileManager.default.createDirectory(at: storage, withIntermediateDirectories:true, attributes:[.posixPermissions:0o700])
            let fd = open(storage.appendingPathComponent("index.lock").path,O_CREAT|O_RDWR|O_NOFOLLOW,0o600)
            guard fd >= 0 else { throw CocoaError(.fileWriteUnknown) }
            defer { close(fd) }
            guard flock(fd,LOCK_EX) == 0 else { throw CocoaError(.fileWriteUnknown) }
            var rows = try readIndex()
            let i = rows.firstIndex { $0.id == task.id }
            guard i.map({ rows[$0].revision ?? 0 }) == expected else {
                tasks = rows; notice = "다른 창에서 작업이 바뀌었습니다. 최신 상태를 확인하세요."; return false
            }
            var copy = task
            copy.revision = (expected ?? 0)+1
            if let i { rows[i] = copy } else { rows.append(copy) }
            try JSONEncoder().encode(rows).write(to:index,options:.atomic)
            tasks = rows
            try FileManager.default.setAttributes([.posixPermissions:0o600], ofItemAtPath:index.path)
            return true
        } catch { notice = "작업 저장 실패 · 기존 기록을 확인하세요. " + error.localizedDescription; return false }
    }
    @discardableResult private func update(_ id: UUID, _ change: (inout ProjectTask) -> Void) -> Bool {
        guard var t=tasks.first(where:{$0.id==id}) else {return false}
        let rev=t.revision ?? 0
        change(&t)
        return commit(t,expected:rev)
    }
    private var queuedHere = [UUID]()
    func cancelQueued(_ id:UUID) {
        guard tasks.first(where:{$0.id==id})?.queued == true else {return}
        queuedHere.removeAll{$0==id}
        update(id) { $0.queued=false; $0.note="분석 대기 취소"; $0.previewData=Data(#"{"status":"CANCELLED"}"#.utf8) }
    }
    func drain(_ requested: UUID? = nil) {
        if let id=requested,!queuedHere.contains(id) {queuedHere.append(id)}
        while !busy && !queuedHere.isEmpty {
            let id=queuedHere.removeFirst()
            guard let task=tasks.first(where:{$0.id==id && $0.queued == true}),
                  update(id,{$0.queued=false}) else {continue}
            run(task,action:"plan",args:["project","plan",task.root.path,"--request",task.request,"--heuristic"])
        }
    }
    func enableExecution(_ id: UUID) {
        guard !busy,let t=tasks.first(where:{$0.id==id}),t.studioSpec==nil,t.status=="PROPOSED",t.snapshot != nil,t.jobID==nil else {return}
        update(id) { $0.mode=JobMode.codex.rawValue; $0.files=$0.graph.suggested; $0.independent=false }
    }
    @discardableResult func newRequest(root: URL, text: String, mode: JobMode, parent:ProjectTask?=nil) -> UUID? {
        let canonical=root.resolvingSymlinksInPath().standardizedFileURL
        if let parent, parent.root.path != canonical.path || !tasks.contains(where:{$0.id==parent.id && $0.root.path==canonical.path}) {
            notice="이 대화의 프로젝트와 일치하지 않습니다."; return nil
        }
        let directory=storage.appendingPathComponent("jobs/\(UUID().uuidString)",isDirectory:true)
        guard canonical.path != "/", !directory.resolvingSymlinksInPath().path.hasPrefix(canonical.path+"/"),directory.path != canonical.path else {
            notice="프로젝트 외부에 작업 사본을 저장할 수 있어야 합니다.";return nil
        }
        var task=ProjectTask(text:text,root:canonical,directory:directory,mode:mode.rawValue,cliPath:parent?.cliPath ?? executable.path)
        task.threadID=parent?.session
        task.parentID=parent?.id
        task.context=parent?.request
        task.queued=true
        guard !text.isEmpty,task.request.utf8.count<=1500 else {
            notice="대화가 1,500바이트를 넘습니다. 새 대화에서 필요한 내용을 요약해 주세요.";return nil
        }
        do {
            try FileManager.default.createDirectory(at:directory.appendingPathComponent("copies"),withIntermediateDirectories:true,attributes:[.posixPermissions:0o700])
            guard commit(task,expected:nil) else {return nil}
            notice=""
            drain(task.id)
            return task.id
        } catch { notice=error.localizedDescription;return nil }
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
        var args = ["project","parallel-plan",t.root.path,"--output-dir",t.directory.appendingPathComponent("copies").path,"--request",t.request,"--snapshot",snapshot]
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
            let stop=capture.appendingPathComponent("stop")
            p.environment?["BLUSIL_STOP_FILE"]=stop.path
            p.standardOutput = stdout; p.standardError = stderr; p.standardInput = input
            try p.run()
            process = p; busy = true; activeID = t.id; operation = action == "plan" ? "프로젝트 분석 중" : requiresTransfer ? "전송 범위 확인 중" : "CLI 검증 중"
            stopFile=stop
            canStop=requiresTransfer && (cli.resolvingSymlinksInPath().path == Bundle.main.resourceURL?.appendingPathComponent("Engine/blusil").resolvingSymlinksInPath().path || storageOverride != nil)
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
                                self.notifyIfInactive()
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
                        if FileManager.default.fileExists(atPath:stop.path) {
                            task.note="호출 중단 요청 후 종료 · 원격 과금 여부는 제공자에서 확인하세요."
                            task.events=(task.events ?? [])+[WorkEvent(title:action,status:"중단 요청 후 종료")]
                        } else if let status = result["status"] as? String {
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
                    self.stopFile=nil;self.canStop=false
                    self.busy = false; self.activeID = nil; self.operation = ""
                    try? FileManager.default.removeItem(at: capture)
                    self.drain()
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
    @ViewState private var map: Row = [:]
    @ViewState private var selected: String?
    @ViewState private var excerpt: Row = [:]
    @ViewState private var loading = false
    @ViewState private var filter = ""
    @ViewState private var line = 1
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

struct StudioSpec:Codable {
    var files:[String]=[]
    var jobs=8
    var budget=32
    var worker="codex"
    var review="codex"
    var profile=""
    var memory=false
    // Missing options keep v0.2 checkpoints and their exact request bindings valid.
    var planner:String?
    var stepUp:Bool?
    var missionInput:String?
    var missionReviewRepair:Bool?
    var missionNodePath:String?
    var missionCodexPath:String?
}
struct StudioPrompt:Identifiable {
    var id:String
    var stage:String
    var content:String
    var diff:[String]
    var planLines:[String] {
        guard stage=="plan",let details=ProjectTask.decode(Data(content.utf8))["details"] as? Row,
              let contract=details["contract"] as? Row,let plan=contract["plan"] as? Row,
              let waves=plan["waves"] as? [[String]] else {return []}
        let goals=plan["tasks"] as? [String:Row] ?? [:]
        return waves.enumerated().flatMap { index,paths in
            paths.map { name in
                let goal=goals[name]?["goal"] as? String
                return "\(index+1)단계 · "+name+(goal.map{"  —  "+$0} ?? "")
            }
        }
    }
    var title:String {
        ["send_planner":"AI 작업 분해 입력 검토","send_upgrade":"실패 파일의 Codex Sol 전환 승인","plan":"실행 계획 확인","send_workers":"개발 모델 입력 확인","send_review":"독립 검수 입력 확인",
         "copy":"검증 사본 만들기","test":"신뢰하는 테스트 실행","accept":"테스트를 마친 사본 채택",
         "apply":"원본 프로젝트에 반영","mission_scope":"프로젝트 범위 확인","mission_plan":"전체 작업 계획 승인","mission_send":"Codex 전송 확인","mission_test":"전체 프로젝트 통합 검증 승인","mission_executable":"Codex 실행 파일 신뢰 확인","mission_node":"Node 실행 파일 신뢰 확인"][stage] ?? stage
    }
}

extension DesktopEngine {
    private func notifyIfInactive() {
        if storageOverride==nil && !NSApp.isActive && UserDefaults.standard.object(forKey:"attention") as? Bool != false {
            NSApp.requestUserAttention(.informationalRequest)
        }
    }
    func answerStudio(_ approve:Bool,promptID:String?=nil) {
        guard let prompt, promptID == nil || promptID == prompt.id,let writer,let id=activeID,process?.isRunning==true else {return}
        self.prompt=nil
        do {
            try writer.write(contentsOf:Data(((approve ? prompt.id : "NO")+"\n").utf8))
            event(id,prompt.title,approve ? "승인":"거절")
            operation=approve ? "실행 중":"중단 확인 중"
        } catch { notice="승인 전달 실패 · 자동으로 재전송하지 않습니다.";try? writer.close() }
    }
    func resetStudio(_ t:ProjectTask) {
        guard !busy,t.status=="INTERRUPTED",!FileManager.default.fileExists(atPath:t.directory.appendingPathComponent("flow").path) else {return}
        let config=t.directory.appendingPathComponent("studio.json")
        if FileManager.default.fileExists(atPath:config.path) {
            do {try FileManager.default.moveItem(at:config,to:t.directory.appendingPathComponent("unsent-"+UUID().uuidString))}
            catch {notice=error.localizedDescription;return}
        }
        update(t.id) {$0.studioSpec=nil;$0.studioStatus=nil;$0.note=""}
    }
    func resetMission(_ t:ProjectTask) {
        studio(t,action:"mission-reset")
    }
    func requestStop(_ t:ProjectTask) {
        guard activeID==t.id,process?.isRunning==true,canStop,let stopFile else {return}
        do {
            try Data().write(to:stopFile,options:.atomic)
            canStop=false
            event(t.id,"실행 중단","요청")
            if prompt != nil {answerStudio(false)}
            if transfer != nil {decideTransfer(false)}
            operation="작업 프로세스 종료 확인 중"
        } catch {notice="중단 요청을 기록하지 못했습니다."}
    }
    private func consume(_ record:Data, id:UUID) {
        let data=ProjectTask.decode(record)
        guard let kind=data["event"] as? String else {return}
        switch kind {
        case "prompt":
            guard let token=data["token"] as? String,let stage=data["stage"] as? String,
                  ["plan","send_planner","send_upgrade","send_workers","send_review","copy","test","accept","apply","mission_scope","mission_plan","mission_send","mission_test","mission_executable","mission_node"].contains(stage),
                  let info=data["payload"] as? Row,
                  let json=try? JSONSerialization.data(withJSONObject:info,options:[.prettyPrinted,.sortedKeys,.withoutEscapingSlashes]) else {
                try? writer?.close();return
            }
            let changes=((info["details"] as? Row ?? info)["changes"] as? [Row]) ?? []
            let request=StudioPrompt(id:token,stage:stage,content:String(decoding:json,as:UTF8.self),diff:changes.compactMap{$0["diff"] as? String})
            if stage=="copy" {update(id){$0.observedDiff=request.diff}}
            self.prompt=request
            notifyIfInactive()
            operation=request.title+" 대기"
            event(id,request.title,"승인 대기")
        case "started","returned","failed":
            let label=data["path"] as? String ?? "작업자"
            let role=data["model"] as? String ?? ""
            let status=["started":"실행 중","returned":"응답 수신","failed":"실패"][kind]!
            live[label]=role+" · "+status
            event(id,label+" · "+role,status)
        case "mission_progress","mission_result":
            if kind=="mission_result" { notifyIfInactive() }
            if data["status"] as? String == "MISSION_ACTIVE_ELSEWHERE" {
                notice="다른 창 또는 프로세스에서 실행 중입니다. 완료한 후 마지막 기록을 확인하세요."
                return
            }
            if data["status"] as? String == "MISSION_RESET" {
                update(id) {$0.studioSpec=nil;$0.studioStatus=nil;$0.missionData=nil;$0.summary=nil;$0.note="";$0.tokens=nil}
                return
            }
            update(id) { task in
                var merged=ProjectTask.decode(task.missionData)
                for key in ["scope","plan","objective_unresolved","planning_calls","minimum_execution_calls","execution_budget","total_budget","selection_locked","can_reset","progress","artifact","reason","status","usage","usage_missing"] {
                    if let value=data[key] { merged[key]=value }
                }
                if let progress=data["progress"] as? Row,let status=progress["status"] as? String {
                    task.studioStatus=status
                    let statuses=progress["tasks"] as? [Row] ?? []
                    let done=statuses.filter{$0["status"] as? String=="REVIEWED"}.count
                    task.summary=["미션 작업 검수 \(done) / \(statuses.count)","호출 \(progress["calls"] as? Int ?? 0) / \(progress["budget"] as? Int ?? 0)"]+statuses.map{($0["id"] as? String ?? "")+" · "+($0["status"] as? String ?? "")}
                }
                if let status=data["status"] as? String {task.studioStatus=status;if status != "PASSED" {merged.removeValue(forKey:"artifact")}}
                if kind=="mission_result" {task.note=data["reason"] as? String ?? "";task.tokens=data["usage"] as? [String:Int]}
                task.missionData=try? JSONSerialization.data(withJSONObject:merged)
            }
        case "result":
            notifyIfInactive()
            update(id) { t in
                t.studioStatus=data["status"] as? String
                t.candidate=data["candidate"] as? String
                t.note=data["reason"] as? String ?? ""
                t.refreshSummary()
            }
        case "error":
            update(id) { t in
                if t.studioStatus=="STARTING" {t.studioStatus="INTERRUPTED"}
                t.note=data["reason"] as? String ?? "엔진 오류"
                t.refreshSummary()
            }
        default: break
        }
    }
    func studio(_ t:ProjectTask,action:String,spec:StudioSpec?=nil,retryTask:String?=nil,missionSelection:[String:[String]]?=nil) {
        guard !busy,let stored=tasks.first(where:{$0.id==t.id}),stored.revision==t.revision,
              let options=spec ?? stored.studioSpec, stored.queued != true,stored.jobID==nil else {return}
        let mission=options.missionInput != nil
        let first=action=="run" || action=="mission-prepare"
        if mission {
            let resumable=["PAUSED","INTERRUPTED","BLOCKED","UNCERTAIN","RUNNING"]
            guard (action=="mission-prepare" && stored.studioSpec==nil) ||
                  (action=="mission-objective" && t.status=="MISSION_OBJECTIVE_REVIEW") ||
                  (action=="mission-draft" && t.status=="MISSION_SCOPE_REVIEW") ||
                  (action=="mission-start" && t.status=="MISSION_PLANNED") ||
                  (action=="mission-resume" && resumable.contains(t.status)) ||
                  (action=="mission-repair" && t.status=="BLOCKED") ||
                  (action=="mission-retry" && resumable.contains(t.status) && retryTask != nil) ||
                  (["mission-status","mission-reset"].contains(action) && stored.studioSpec != nil) else {return}
        } else {
            guard (first && stored.studioSpec==nil) || (action=="resume" && ["PAUSED","INTERRUPTED"].contains(t.status)) ||
                  (action=="apply" && t.status=="ACCEPTED" && t.candidate != nil) ||
                  (action=="status" && stored.studioSpec != nil && t.status != "APPLIED") else { return }
        }
        let engine = storageOverride == nil ? Bundle.main.resourceURL!.appendingPathComponent("Engine") :
            URL(fileURLWithPath:ProcessInfo.processInfo.environment["STUDIO_TEST_ENGINE"] ?? FileManager.default.currentDirectoryPath+"/Engine")
        let out=t.directory.appendingPathComponent("stream-"+UUID().uuidString)
        do {
            var cfg=ProjectTask.decode(try JSONEncoder().encode(options))
            cfg["root"]=t.root.path;cfg["request"]=t.request
            if action=="apply" {cfg["candidate"]=t.candidate}
            if action=="mission-retry" {cfg["missionRetryTask"]=retryTask}
            if action=="mission-draft",let missionSelection {cfg["missionSelection"]=missionSelection}
            let bytes=try JSONSerialization.data(withJSONObject:cfg)+Data([10])
            guard FileManager.default.createFile(atPath:out.path,contents:nil,attributes:[.posixPermissions:0o600]) else {throw CocoaError(.fileWriteUnknown)}
            let output=try FileHandle(forWritingTo:out),reader=try FileHandle(forReadingFrom:out)
            let p=Process(),input=Pipe()
            p.executableURL=URL(fileURLWithPath:"/usr/bin/env")
            p.arguments=["python3","-IBu",engine.appendingPathComponent("desktop.py").path,t.directory.path,action]
            p.currentDirectoryURL=engine
            p.environment=["HOME":home.path,"PATH":path,"LANG":"en_US.UTF-8","PYTHONDONTWRITEBYTECODE":"1"]
            let stop=t.directory.appendingPathComponent("stop-"+UUID().uuidString)
            p.environment?["BLUSIL_STOP_FILE"]=stop.path
            p.standardInput=input;p.standardOutput=output;p.standardError=FileHandle.nullDevice
            // Do not mutate the shared job index before the backend acquires its mission lock.
            if first || !mission {
                guard update(t.id,{ task in
                    task.studioSpec=options;task.note=""
                    if first || action=="resume" {task.studioStatus="STARTING"}
                }) else {return}
            }
            try p.run()
            try? output.close()
            process=p;writer=input.fileHandleForWriting;activeID=t.id;busy=true
            stopFile=stop
            live=[:];operation="엔진 확인 중";canStop=first || action=="resume" || (mission && ["mission-start","mission-objective","mission-draft","mission-resume","mission-repair","mission-retry"].contains(action))
            var buffer=Data()
            timer=Timer.scheduledTimer(withTimeInterval:0.15,repeats:true) { [weak self] _ in
                Task { @MainActor in
                    guard let self,self.process===p else {return}
                    let done = !p.isRunning
                    if let bytes=try? reader.readToEnd(){buffer.append(bytes)}
                    while let pos=buffer.firstIndex(of:10) {
                        self.consume(Data(buffer[..<pos]),id:t.id)
                        buffer.removeSubrange(...pos)
                    }
                    if done {
                        self.timer?.invalidate();self.timer=nil
                        try? reader.close();try? self.writer?.close()
                        self.writer=nil;self.process=nil;self.prompt=nil
                        if p.terminationStatus != 0 || self.tasks.first(where:{$0.id==t.id})?.studioStatus=="STARTING" {
                            self.update(t.id) { row in
                                if row.studioSpec != nil && ["STARTING","RUNNING"].contains(row.studioStatus ?? "") {row.studioStatus="INTERRUPTED"}
                                if p.terminationStatus != 0 && row.note.isEmpty {row.note="엔진 종료 · 상태를 재확인하세요."}
                            }
                        }
                        self.stopFile=nil
                        self.busy=false;self.operation="";self.activeID=nil;self.canStop=false
                        try? FileManager.default.removeItem(at:out)
                        self.drain()
                    }
                }
            }
            do { try writer?.write(contentsOf:bytes) } catch {try? writer?.close();notice="요청 전달 실패"}
        } catch {
            notice=error.localizedDescription
            if first {update(t.id){$0.studioSpec=nil;$0.studioStatus=nil;$0.missionData=nil}}
            try? FileManager.default.removeItem(at:out)
        }
    }
}

struct UsageSummary {
    var input=0, cached=0, output=0, count=0
    init(_ rows:[[String:Int]]) {
        for r in rows {
            guard let i=r["input_tokens"],let c=r["cached_input_tokens"],let o=r["output_tokens"],
                  c>=0,c<=i,i<100_000_000_000,o>=0,o<100_000_000_000 else {continue}
            input+=i;cached+=c;output+=o;count+=1
        }
    }
    func price(input rate:Double,cached cacheRate:Double,output outRate:Double) -> Double? {
        guard count>0,[rate,cacheRate,outRate].allSatisfy({$0.isFinite && $0>=0}) else {return nil}
        return (Double(input-cached)*rate + Double(cached)*cacheRate + Double(output)*outRate)/1_000_000
    }
}
extension ProjectTask {
    var usageRows:[[String:Int]] {
        if studioSpec != nil {return tokens.map{[$0]} ?? []}
        return ((previousJobs ?? [])+[jobData].compactMap{$0}).flatMap { data -> [[String:Int]] in
            let plan=Self.decode(data)["plan"] as? Row
            guard let proof=plan?["codex_sol"] as? Row else {return []}
            var attempts=(proof["cards"] as? [Row] ?? []).flatMap{$0["attempts"] as? [Row] ?? []}
            if let review=proof["review"] as? Row {attempts.append(review)}
            return attempts.compactMap{ ($0["receipt"] as? Row)?["usage"] as? [String:Int] }
        }
    }
}
