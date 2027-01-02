import Foundation
@main struct MissionGraphTest {
    @MainActor static func wait(_ message:String,until f:()->Bool) async throws {
        let deadline=Date().addingTimeInterval(90)
        while !f(){if Date()>deadline{throw NSError(domain:message,code:1)};try await Task.sleep(for:.milliseconds(100))}
    }
    @MainActor static func main() async throws {
        let base=URL(fileURLWithPath:CommandLine.arguments[1])
        let root=base.appendingPathComponent("web")
        let storage=base.appendingPathComponent("mission-storage")
        let engine=DesktopEngine(storageOverride:storage)
        engine.chooseCLI(URL(fileURLWithPath:CommandLine.arguments[2]))
        guard let id=engine.newRequest(root:root,text:"src/a.ts value",mode:.plan) else{exit(1)}
        try await wait("baseline",until:{!engine.busy})
        guard let task=engine.tasks.first(where:{$0.id==id}) else{exit(2)}
        let plan:Row=["goal":"Set value","requirements":[["id":"r","acceptance":"Value is one","tests":["tests/a.test.ts"]]],"tasks":[["id":"a","requirement":"r","path":"src/a.ts","goal":"Set value to one","anchor":"value = 0","context":[] as [String],"depends_on":[] as [String]]]]
        var opts=StudioSpec(jobs:2,budget:6)
        opts.missionInput=String(decoding:try JSONSerialization.data(withJSONObject:plan),as:UTF8.self)
        opts.missionReviewRepair=false
        opts.missionNodePath=CommandLine.arguments[3]
        engine.studio(task,action:"mission-prepare",spec:opts)
        try await wait("mission prepare",until:{!engine.busy})
        guard let prepared=engine.tasks.first(where:{$0.id==id}),prepared.status=="MISSION_PLANNED" else{print(engine.tasks.last?.note ?? "-");exit(3)}
        guard let view=ProjectTask.decode(prepared.missionData)["plan"] as? Row,(view["tasks"] as? [Row])?.count==1 else{exit(4)}
        engine.studio(prepared,action:"mission-start")
        try await wait("whole plan approval",until:{engine.prompt != nil || !engine.busy})
        guard engine.prompt?.stage=="mission_plan",engine.prompt?.content.contains("src/a.ts")==true else{print(engine.tasks.last?.note ?? "-");exit(5)}
        guard let planPrompt=engine.prompt else {exit(13)}
        engine.answerStudio(true,promptID:planPrompt.id)
        try await wait("Node executable trust",until:{engine.prompt != nil || !engine.busy})
        guard let nodePrompt=engine.prompt,nodePrompt.stage=="mission_node",
              nodePrompt.content.contains("sha256"),nodePrompt.content.contains("node") else{print(engine.tasks.last?.note ?? "-");exit(14)}
        // A stale sheet cannot accidentally authorize the new executable prompt.
        engine.answerStudio(true,promptID:planPrompt.id)
        guard engine.prompt?.id==nodePrompt.id else{exit(15)}
        engine.answerStudio(true,promptID:nodePrompt.id)
        try await wait("exact external transfer",until:{engine.prompt != nil || !engine.busy})
        guard engine.prompt?.stage=="mission_send",engine.prompt?.content.contains("export const value = 0;")==true else{print(engine.tasks.last?.note ?? "-");exit(6)}
        engine.answerStudio(false)
        try await wait("paused",until:{!engine.busy})
        guard let paused=engine.tasks.first(where:{$0.id==id}),paused.status=="PAUSED" else{print(engine.tasks.last?.note ?? "-");exit(7)}
        let record=ProjectTask.decode(try Data(contentsOf:paused.directory.appendingPathComponent("mission/mission.json")))
        guard (record["calls"] as? [Row])?.isEmpty==true else{exit(8)}
        let restored=DesktopEngine(storageOverride:storage)
        guard let saved=restored.tasks.first(where:{$0.id==id}),saved.status=="PAUSED",saved.missionData != nil else{exit(9)}
        restored.studio(saved,action:"mission-status")
        try await wait("status",until:{!restored.busy})
        guard let checked=restored.tasks.first(where:{$0.id==id}),checked.status=="PAUSED" else{exit(10)}
        restored.studio(checked,action:"mission-resume")
        try await wait("resume gate",until:{restored.prompt != nil || !restored.busy})
        guard restored.prompt?.stage=="mission_plan" else{exit(11)}
        restored.answerStudio(false)
        try await wait("resume denial",until:{!restored.busy})
        guard let text=try? String(contentsOf:root.appendingPathComponent("src/a.ts"),encoding:.utf8),text.contains("value = 0") else{exit(12)}
        print("PASS native mission prepare, full-plan approval, explicit Node trust, stale prompt denial, exact packet refusal, checkpoint persistence, read-only status, resume refusal, original unchanged, 0 model calls")
    }
}
