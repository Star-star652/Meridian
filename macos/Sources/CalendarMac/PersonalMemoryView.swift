import SwiftUI

@MainActor
struct PersonalMemoryView: View {
    @ObservedObject var memory: PersonalMemory
    @ObservedObject var model: ModelService
    @State private var filter = 0
    @State private var search = ""
    @State private var edit: MemoryCard?

    private var visible: [MemoryCard] {
        memory.cards.filter { card in
            let tab = card.confirmed == 1 ? 1 : (card.supported == 1 ? 0 : 2)
            return (search.isEmpty ? tab == filter : ([card.label,card.detail]+card.aliases).joined().localizedCaseInsensitiveContains(search))
        }
    }

    var body: some View {
        VStack(alignment:.leading,spacing:16) {
            HStack {
                Text("个人记忆").font(MeridianTheme.heading)
                Spacer()
                Button { Task { await memory.refresh() } } label: { Image(systemName:"arrow.clockwise") }
                    .help("刷新记忆").buttonStyle(MeridianActionStyle())
                Button { edit = MemoryCard() } label: { Label("添加",systemImage:"plus") }
                    .buttonStyle(MeridianActionStyle(prominent:true))
            }
            Text(memory.error ?? memory.status?.summary ?? "正在连接 model-host…")
                .foregroundStyle(memory.error == nil ? MeridianTheme.secondary : MeridianTheme.accent)
            if let status = memory.status {
                HStack(spacing:22) {
                    setting("后台整理","learning",status.learning)
                    setting("使用已确认记忆","enabled",status.enabled)
                    Spacer()
                    if let recall = model.lastRecall {
                        Text("最近匹配 · " + recall).foregroundStyle(MeridianTheme.secondary)
                    }
                }.toggleStyle(.switch).controlSize(.small)
            }
            HStack {
                Picker("筛选",selection:$filter) {
                    Text("待确认").tag(0)
                    Text("已确认").tag(1)
                    Text("单次线索").tag(2)
                }.labelsHidden().pickerStyle(.segmented).disabled(!search.isEmpty)
                TextField("搜索全部",text:$search).textFieldStyle(.roundedBorder).frame(width:170)
            }
            if visible.isEmpty {
                Spacer()
                Text(search.isEmpty ? ["暂无需要确认的记忆","确认后的记忆会显示在这里","暂无单次线索"][filter] : "没有匹配的记忆")
                    .frame(maxWidth:.infinity).foregroundStyle(MeridianTheme.secondary)
                Spacer()
            } else {
                ScrollView {
                    LazyVStack(spacing:9) {
                        ForEach(visible) { card in
                            Button { edit=card } label: {
                                HStack(spacing:16) {
                                    Text(card.typeName).font(.caption).foregroundStyle(MeridianTheme.secondary)
                                    VStack(alignment:.leading,spacing:5) {
                                        Text(card.label).font(.headline)
                                        let info = card.kind=="person" ? card.aliases.joined(separator:"、") : card.detail
                                        if !info.isEmpty { Text(info).lineLimit(2).foregroundStyle(MeridianTheme.secondary) }
                                    }
                                    Spacer()
                                    Text(card.confirmed==1 ? "已确认" : "\(card.mentions) 段").font(.caption)
                                    Image(systemName:"chevron.right").font(.caption)
                                }.frame(maxWidth:.infinity,alignment:.leading).padding(16).meridianSurface()
                            }.buttonStyle(.plain)
                        }
                    }
                }
            }
            Text("仅已确认且匹配的内容会用于 DeepSeek。原始转写和已有日程保持不变。")
                .font(.caption).foregroundStyle(MeridianTheme.secondary)
        }
        .padding(26).frame(minWidth:580,minHeight:480)
        .foregroundStyle(MeridianTheme.ink).background(MeridianTheme.canvas)
        .task {
            while !Task.isCancelled {
                await memory.refresh()
                do { try await Task.sleep(nanoseconds: 8_000_000_000) } catch { return }
            }
        }
        .sheet(item:$edit) { card in
            MemoryEditor(memory:memory,card:card) { filter=1; search="" }
        }
    }

    private func setting(_ title: String,_ key: String,_ value: Bool) -> some View {
        Toggle(title,isOn:Binding(get:{value},set:{ next in
            Task { memory.error = await memory.change("settings",[key:next]) }
        }))
    }
}

@MainActor
private struct MemoryEditor: View {
    @ObservedObject var memory: PersonalMemory
    @State private var card: MemoryCard
    @State private var spellings: String
    @State private var evidence: [MemoryExample] = []
    @State private var error: String?
    @State private var busy = false
    @State private var removing = false
    @Environment(\.dismiss) private var dismiss
    let saved: () -> Void

    init(memory: PersonalMemory, card: MemoryCard, saved: @escaping () -> Void) {
        self.memory = memory
        _card = State(initialValue:card)
        let originals = (card.confirmed == 0 && !card.id.isEmpty ? [card.label] : []) + card.aliases
        _spellings = State(initialValue:originals.joined(separator:"、"))
        self.saved = saved
    }

    var body: some View {
        VStack(alignment:.leading,spacing:16) {
            Text(card.id.isEmpty ? "添加记忆" : "核对记忆").font(.title2.bold())
            if card.id.isEmpty {
                Picker("类型",selection:$card.kind) {
                    ForEach(MemoryCard.types,id:\.0) { option in Text(option.1).tag(option.0) }
                }.pickerStyle(.segmented).labelsHidden()
            }
            Text(card.kind=="person" ? "正确姓名" : "匹配主题").font(.headline)
            TextField(card.kind=="person" ? "填写准确的姓名" : "例如 读书会",text:$card.label)
            if card.kind=="person" {
                Text("允许纠正的误写").font(.headline)
                TextField("多个写法用顿号隔开",text:$spellings)
                Text("不同的人请移除对应写法，另行添加。正确姓名会自动从误写中排除。").font(.caption)
            } else {
                Text("具体内容").font(.headline)
                TextField("例如 提前15分钟提醒",text:$card.detail,axis:.vertical).lineLimit(2...4)
            }
            ForEach(evidence.indices,id:\.self) { i in
                Text(evidence[i].day + "　" + evidence[i].snippet)
                    .font(.caption).foregroundStyle(MeridianTheme.secondary).lineLimit(2)
            }
            if let error { Text(error).foregroundStyle(MeridianTheme.accent) }
            HStack {
                if !card.id.isEmpty {
                    Button(card.confirmed==1 ? "忘记" : "忽略",role:.destructive) { removing=true }
                }
                Spacer()
                Button("取消") { dismiss() }.keyboardShortcut(.cancelAction)
                Button(card.confirmed==1 ? "保存" : "确认并保存") { submit(false) }
                    .keyboardShortcut(.defaultAction).disabled(card.label.isEmpty)
            }.disabled(busy)
        }.padding(24).frame(width:470).textFieldStyle(.roundedBorder)
        .task { if !card.id.isEmpty { evidence = await memory.evidence(card.id) } }
        .confirmationDialog("移除此记忆和关联线索？原日程和转写不受影响。",isPresented:$removing) {
            Button("移除",role:.destructive) { submit(true) }
        }
    }

    private func submit(_ remove: Bool) {
        let names = spellings.components(separatedBy:CharacterSet(charactersIn:"、,，\n"))
            .map { $0.trimmingCharacters(in:.whitespacesAndNewlines) }.filter { !$0.isEmpty && $0 != card.label }
        let args: [String:Any] = ["id":card.id,"version":card.version,"kind":card.kind,"label":card.label,
                                  "detail":card.detail,"aliases":names]
        busy = true
        Task {
            error = await memory.change(remove ? "forget" : "save",args)
            busy = false
            if error==nil { if !remove { saved() }; dismiss() }
        }
    }
}
