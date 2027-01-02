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
    }
}
