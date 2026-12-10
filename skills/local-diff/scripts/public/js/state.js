// 画面全体で共有する状態と、どのファイルからも使う小さな道具。

export const $ = (sel, root = document) => root.querySelector(sel);
export const esc = (s) =>
  String(s).replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' })[c]);

// localStorage はブラウザの設定で使えないことがある。使えなくても画面は動かす。
export const store = {
  get(key, fallback) {
    try {
      const v = localStorage.getItem(key);
      return v == null ? fallback : JSON.parse(v);
    } catch {
      return fallback;
    }
  },
  set(key, value) {
    try {
      localStorage.setItem(key, JSON.stringify(value));
    } catch {
      // 保存できなくても、開いている間の表示には影響しない
    }
  },
};

export const prefs = Object.assign(
  // sidebar は、利用者が出し入れするまでは画面の幅で決める。狭い画面でファイル一覧が差分を押しつぶさないようにするため。
  // mode の既定は「push 前」。まだ push していない変更（push していないコミットと、未コミットの変更）を見せる。
  // この画面は push する前の確認に使うので、push したらリモートに届くものを最初に出す。
  { view: 'unified', ctx: '3', ws: false, theme: 'auto', sidebar: window.innerWidth >= 900, mode: 'unpushed' },
  store.get('ldiff:prefs', {}),
);
export const savePrefs = () => store.set('ldiff:prefs', prefs);

export const S = {
  refs: null, // リポジトリ名、ブランチの一覧、既定の比較元
  base: null, // いま選んでいる比較元
  data: null, // 直近に受け取った差分
  etag: null,
  query: null,
  viewed: {}, // 「パス + 変更内容のハッシュ」→ 確認した時刻
  open: new Map(), // パス → 利用者が手で開閉した状態（なければ既定に従う）
  forceBig: new Set(), // 大きな差分を「表示する」と選んだパス
  preview: new Set(), // Markdown を整形した表示（プレビュー）に切り替えているパス
  closedDirs: new Set(),
  filter: '',
};

export const main = $('#main');
export const filesEl = $('#files');
export const treeEl = $('#tree');
export const sections = new Map(); // パス → そのファイルの <section>

// これより行数の多い差分は、押されるまで描かない（描画に時間がかかるため）。
export const BIG_LINES = 2000;
// 自動生成されるファイル。中身を読むことがまれなので、最初は畳んでおく。
export const GENERATED = /(^|\/)(package-lock\.json|yarn\.lock|pnpm-lock\.yaml|bun\.lockb?|composer\.lock|Gemfile\.lock|Cargo\.lock|go\.sum|poetry\.lock|uv\.lock|Podfile\.lock)$|\.min\.(js|css)$/;
export const STATUS_LETTER = { added: 'A', deleted: 'D', modified: 'M', renamed: 'R', copied: 'C' };
export const STATUS_LABEL = { added: '追加', deleted: '削除', modified: '変更', renamed: '名前の変更', copied: 'コピー' };

// ---------------------------------------------------------------- 確認済み

const viewedKey = (f) => `${f.path}\n${f.hash}`;
export const isViewed = (f) => viewedKey(f) in S.viewed;
export function setViewed(f, on) {
  if (on) S.viewed[viewedKey(f)] = Date.now();
  else delete S.viewed[viewedKey(f)];
  store.set(`ldiff:viewed:${S.refs.root}`, S.viewed);
}
// 変更内容が変わると別のキーになるので、古いキーが残り続ける。30 日たったものは捨てる。
export function pruneViewed() {
  const limit = Date.now() - 30 * 24 * 60 * 60 * 1000;
  for (const k of Object.keys(S.viewed)) if (S.viewed[k] < limit) delete S.viewed[k];
}
