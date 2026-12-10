// まだコミットしていない変更を調べ、画面で選ばれたファイルをコミットする。
// このツールでリポジトリを書き換えるのは、ここの commitFiles だけ。

// git status --porcelain=v1 -z の出力を、ファイルの一覧に直す。
// 1 件は「XY パス」の形で、X がステージ済みの状態、Y が作業中のファイルの状態を表す。
export function parseStatus(out) {
  const parts = out.split('\0');
  const list = [];
  for (let i = 0; i < parts.length; i++) {
    const entry = parts[i];
    if (entry.length < 4) continue;
    const x = entry[0];
    const y = entry[1];
    const item = { path: entry.slice(3), status: 'modified' };
    // 名前の変更とコピーは、次の区切りに元のパスが入っている。
    if ('RC'.includes(x) || 'RC'.includes(y)) item.from = parts[++i];
    if (item.path.endsWith('/')) continue; // 入れ子になった別のリポジトリ。差分の画面にも出していない
    if (x === '?') {
      item.status = 'added';
      item.untracked = true;
    } else if (x === 'U' || y === 'U' || (x === y && 'AD'.includes(x))) item.status = 'conflict';
    else if (x === 'D' || y === 'D') item.status = 'deleted';
    else if (x === 'R' || y === 'R') item.status = 'renamed';
    else if (x === 'C' || y === 'C') item.status = 'copied';
    else if (x === 'A') item.status = 'added';
    list.push(item);
  }
  return list;
}

// まだコミットしていない変更のあるファイル（ステージ済み・未ステージ・未追跡）。
// 画面のコミットボタンは、この一覧から選ばれたものをコミットする。
export async function readPending(repo) {
  return parseStatus(await repo.git(['status', '--porcelain=v1', '-z', '--untracked-files=all']));
}

// 利用者に見せて直してもらう種類の失敗。HTTP では 400 で返す。
export class UserError extends Error {}

// 選ばれたファイルの、今の内容をコミットする。選ばれなかったファイルは、ステージ済みでもコミットに入れない。
export async function commitFiles(repo, message, paths) {
  const pending = await readPending(repo);
  const byPath = new Map(pending.map((p) => [p.path, p]));
  // 画面を開いてからコミットするまでの間に、変更が取り消されたファイルは外す。
  // 一覧にあるパスしか git に渡さないので、リポジトリの外のパスを指定されても何も起きない。
  const chosen = [...new Set(paths)].filter((p) => byPath.has(p));
  if (!chosen.length) throw new UserError('コミットできる変更がありません。画面を更新して、もう一度選んでください。');
  const conflict = chosen.find((p) => byPath.get(p).status === 'conflict');
  if (conflict) throw new UserError(`競合が残っているファイルは、ここからはコミットできません: ${conflict}`);

  // 名前を変えたファイルは、元の名前が消えたことも一緒にコミットする。
  const sources = chosen.filter((p) => byPath.get(p).status === 'renamed').map((p) => byPath.get(p).from);
  const spec = [...chosen, ...sources];
  await repo.git(['add', '-A', '--', ...chosen], { literal: true });
  // 元の名前は、たいていもうステージ済みで、git add に渡すと「そんなファイルはない」と断られる。
  // ステージがまだの場合だけ意味があるので、断られても先へ進む。
  for (const from of sources) await repo.git(['add', '-A', '--', from], { literal: true }).catch(() => {});
  // 全部を選んだときは、ふつうのコミットにする。マージの途中でもコミットできるようにするため
  // （ファイルを指定したコミットは、マージの途中では git が受け付けない）。
  const all = chosen.length === pending.length;
  await repo.git(['commit', '-m', message, ...(all ? [] : ['--only', '--', ...spec])], { literal: true });
  return { sha: (await repo.git(['rev-parse', '--short', 'HEAD'])).trim(), count: chosen.length };
}
