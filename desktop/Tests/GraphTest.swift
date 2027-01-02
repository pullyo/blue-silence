import Foundation
@main struct GraphTest {
    static func row(_ id:String,_ path:String,_ deps:[String]) -> Row { ["card_id":id,"write_scope":[path],"depends_on":deps] }
    @MainActor static func wait(_ message:String, until f:()->Bool) async throws {
        let deadline = Date().addingTimeInterval(15)
        while !f() { if Date()>deadline { throw NSError(domain:message,code:1) }; try await Task.sleep(for:.milliseconds(100)) }
    }
    @MainActor static func main() async throws {
        let independent = AssignmentGraph([row("a","a.py",[]),row("b","b.py",[]),row("c","c.py",[])])
        precondition(independent.valid && independent.suggested == ["a.py","b.py"] && independent.waves.count == 1)
        let dependent = AssignmentGraph([row("a","a.py",["b"]),row("b","b.py",[]),row("c","c.py",["a"])])
        precondition(dependent.valid && dependent.suggested == ["b.py"] && dependent.waves.map { $0.map(\.id) } == [["b"],["a"],["c"]])
        precondition(!AssignmentGraph([row("a","a.py",["b"]),row("b","b.py",["a"])]).valid)
        precondition(!AssignmentGraph([row("a","a.py",["missing"])]).valid)
        precondition(!AssignmentGraph([row("a","a.py",[]),row("a","b.py",[])]).valid)
        precondition(!AssignmentGraph([row("a","a.py",[]),row("b","a.py",[])]).valid)
        print("PASS 6 static graph cases")
        let base=URL(fileURLWithPath:CommandLine.arguments[1]), root=base.appendingPathComponent("repo")
        let engine=DesktopEngine(storageOverride:base.appendingPathComponent("storage"))
        guard CommandLine.arguments.count == 3 else { print("Pass the explicitly selected blusil executable."); exit(1) }
        engine.chooseCLI(URL(fileURLWithPath:CommandLine.arguments[2]))
        engine.newRequest(root:root,text:"calc.py add and label.py label",mode:.codex)
        try await wait("plan",until:{!engine.busy})
        guard let t=engine.tasks.last,t.status=="PROPOSED",t.graph.valid,t.files.count == 2,!t.independent else {print(engine.tasks.last?.note ?? "",engine.tasks.last?.status ?? "");exit(2)}
        print("PASS real CLI auto selection, explicit independence remains false")
        engine.propose(t)
        try await wait("transfer",until:{engine.transfer != nil || !engine.busy})
        guard let transfer=engine.transfer,transfer.contains("calc.py"),transfer.contains("label.py") else {print(engine.tasks.last?.note ?? "");exit(3)}
        engine.decideTransfer(false);try await wait("decline",until:{!engine.busy})
        guard let finished=engine.tasks.last,finished.jobID==nil,finished.note=="전송하지 않았습니다.",finished.events?.contains(where:{$0.title=="외부 모델 전송" && $0.status=="거절"}) == true else {exit(4)}
        print("PASS 2-file consent preview + NO and truthful timeline, 0 calls")
        engine.newRequest(root:root,text:"calc.py add and total.py total",mode:.codex)
        try await wait("dependent",until:{!engine.busy})
        guard let d=engine.tasks.last,d.status=="PROPOSED",d.graph.valid,d.files==["calc.py"] else {print(engine.tasks.last?.status ?? "",engine.tasks.last?.files ?? []);exit(5)}
        print("PASS actual CLI dependency graph recommends prerequisite only")
        let restored=DesktopEngine(storageOverride:base.appendingPathComponent("storage"))
        guard restored.tasks.count==2,restored.tasks.last?.files==["calc.py"],restored.tasks.first?.events?.isEmpty==false else {exit(6)}
        print("PASS persistent assignments and progress events")
        let cli=URL(fileURLWithPath:CommandLine.arguments[2])
        let overview=ProjectReader.read(cli:cli,arguments:["map",root.path,"--limit","40"])
        guard let snapshot=overview["snapshot_sha256"] as? String,
              let entries=overview["entries"] as? [Row], entries.contains(where:{$0["path"] as? String == "calc.py"}) else {exit(7)}
        let read=ProjectReader.read(cli:cli,arguments:["read",root.path,"calc.py","1","2","--snapshot",snapshot])
        guard let content=read["text"] as? String, content.contains("return a-b") else {exit(8)}
        let stale=ProjectReader.read(cli:cli,arguments:["read",root.path,"calc.py","1","2","--snapshot",String(repeating:"0",count:64)])
        guard stale["error"] is String else {exit(9)}
        let untracked=ProjectReader.read(cli:cli,arguments:["read",root.path,".git/config","1","1","--snapshot",snapshot])
        guard untracked["error"] is String else {exit(10)}
        print("PASS map, bounded read, stale snapshot and untracked path rejection")
        let secondWindow = DesktopEngine(storageOverride:base.appendingPathComponent("storage"))
        secondWindow.chooseCLI(cli)
        let oldIDs = Set(secondWindow.tasks.map(\.id))
        engine.newRequest(root:root,text:"calc.py add",mode:.plan)
        try await wait("plan-3",until:{!engine.busy})
        let planItem = engine.tasks.last!
        print("plan",planItem.status,"selected",planItem.files.count)
        engine.propose(planItem)
        print("plan propose starts",engine.busy)
        let afterA = DesktopEngine(storageOverride:base.appendingPathComponent("storage"))
        print("before",oldIDs.count,"after A",afterA.tasks.count)
        secondWindow.newRequest(root:root,text:"label.py label",mode:.plan)
        try await wait("plan-4",until:{!secondWindow.busy})
        let finalEngine = DesktopEngine(storageOverride:base.appendingPathComponent("storage"))
        print("after B",finalEngine.tasks.count,"expected",oldIDs.count+2,"A new entry present",finalEngine.tasks.contains(where:{$0.id==planItem.id}),"A directory present",FileManager.default.fileExists(atPath:planItem.directory.path))
        guard finalEngine.tasks.count == oldIDs.count+2,finalEngine.tasks.contains(where:{$0.id==planItem.id}) else {exit(11)}
        guard !engine.busy else {exit(12)}
        engine.enableExecution(planItem.id)
        guard let converted=engine.tasks.first(where:{$0.id==planItem.id}), converted.mode==JobMode.codex.rawValue,converted.files==["calc.py"],converted.snapshot==planItem.snapshot,engine.transfer==nil else {exit(13)}
        engine.newRequest(root:root,text:"label.py label",mode:.plan,parent:converted)
        let follow=engine.tasks.last!
        engine.newRequest(root:root,text:"calc.py add",mode:.plan)
        guard engine.tasks.last?.status=="QUEUED" else {exit(14)}
        try await wait("drain",until:{!engine.busy && !engine.tasks.contains(where:{$0.status=="QUEUED"})})
        guard follow.session == converted.session,follow.request.contains("calc.py add"),follow.request.contains("label.py label"),engine.tasks.last?.session != follow.session else {exit(15)}
        let before=engine.tasks.count
        engine.newRequest(root:base,text:"wrong folder",mode:.plan,parent:converted)
        guard engine.tasks.count==before else {exit(16)}
        let damaged=base.appendingPathComponent("bad")
        try FileManager.default.createDirectory(at:damaged,withIntermediateDirectories:true)
        let damagedFile=damaged.appendingPathComponent("tasks.json")
        try Data("invalid".utf8).write(to:damagedFile)
        let broken=DesktopEngine(storageOverride:damaged)
        broken.newRequest(root:root,text:"calc.py add",mode:.plan)
        guard !broken.busy,try Data(contentsOf:damagedFile)==Data("invalid".utf8) else {exit(17)}
        print("PASS multi-window history, plan conversion, session, queue, project boundary and damaged storage")
        var spec=StudioSpec()
        spec.files=["calc.py","label.py"]
        engine.studio(converted,action:"run",spec:spec)
        try await wait("plan gate",until:{engine.prompt != nil || !engine.busy})
        guard engine.prompt?.stage=="plan" else {print(engine.tasks.first(where:{$0.id==converted.id})?.note ?? "-");exit(18)}
        engine.answerStudio(false)
        try await wait("pause",until:{!engine.busy})
        guard let paused=engine.tasks.first(where:{$0.id==converted.id}),paused.status=="PAUSED" else {exit(19)}
        engine.studio(paused,action:"resume")
        try await wait("resume",until:{engine.prompt != nil || !engine.busy})
        guard engine.prompt?.stage=="plan" else {exit(20)}
        engine.answerStudio(true)
        try await wait("worker gate",until:{engine.prompt != nil || !engine.busy})
        guard engine.prompt?.stage=="send_workers" else {exit(21)}
        engine.answerStudio(false)
        try await wait("no dispatch",until:{!engine.busy})
        guard engine.tasks.first(where:{$0.id==converted.id})?.status=="PAUSED" else {exit(22)}
        let usage=UsageSummary([["input_tokens":1000000,"cached_input_tokens":200000,"output_tokens":100000]])
        guard usage.price(input:2,cached:1,output:4).map({abs($0-2.2)<0.00001})==true,UsageSummary([]).price(input:2,cached:1,output:4)==nil else {exit(23)}
        print("PASS native Swift to P4 plan, pause, resume and decline at actual worker gate; zero AI calls")
        var ai=StudioSpec()
        ai.planner="codex"
        let selected=engine.tasks.last!
        engine.studio(selected,action:"run",spec:ai)
        try await wait("planner",until:{engine.prompt != nil || !engine.busy})
        guard engine.prompt?.stage=="send_planner",engine.prompt?.content.contains("calc.py")==true else {print(engine.tasks.last?.note ?? "no prompt");exit(24)}
        engine.answerStudio(false)
        try await wait("planner-declined",until:{!engine.busy})
        guard engine.tasks.last?.status=="PAUSED" else {exit(25)}
        print("PASS native AI planning consent and decline with no dispatch")
    }
}
