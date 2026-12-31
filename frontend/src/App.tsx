const slots = [
  { index: 1, hint: "当前主攻项目" },
  { index: 2, hint: "并行推进项目" },
  { index: 3, hint: "随时切换的副线" },
];

export default function App() {
  return (
    <div className="flex min-h-full flex-col bg-paper text-ink">
      <header className="mx-auto flex w-full max-w-6xl items-end justify-between px-8 pb-8 pt-12">
        <div>
          <p className="mb-2 text-xs font-medium uppercase tracking-[0.28em] text-accent">
            Personal Console
          </p>
          <h1 className="text-3xl font-semibold tracking-tight">TopPage</h1>
          <p className="mt-2 text-sm text-muted">
            顺应工作记忆上限的个人中控台 · 前台只保留 3 个活跃槽位
          </p>
        </div>
        <span className="rounded-full border border-line bg-card px-3 py-1 text-xs text-muted">
          底座骨架 · Slice 0
        </span>
      </header>

      <main className="mx-auto w-full max-w-6xl flex-1 px-8 pb-12">
        <section className="grid gap-5 md:grid-cols-3">
          {slots.map((slot) => (
            <article
              key={slot.index}
              className="flex min-h-[260px] flex-col justify-between rounded-2xl border border-dashed border-line bg-card p-6 shadow-paper"
            >
              <div className="flex items-center justify-between">
                <span className="text-xs font-medium uppercase tracking-[0.2em] text-accent">
                  Slot 0{slot.index}
                </span>
                <span className="h-2 w-2 rounded-full bg-line" />
              </div>
              <div>
                <p className="text-lg font-medium">空槽位</p>
                <p className="mt-1 text-sm text-muted">{slot.hint}</p>
              </div>
            </article>
          ))}
        </section>
      </main>

      <footer className="mx-auto w-full max-w-6xl px-8 pb-8 text-xs text-muted">
        后台冷库与全文检索将在后续切片接入
      </footer>
    </div>
  );
}
