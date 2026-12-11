# git の短縮
# cb / branchcreate / fd / gld は、develop ブランチがあるリポジトリを前提にしている。

alias branchcreate='(){git checkout -b $1 && fd && git reset --hard origin/develop && git push origin HEAD && git branch -u origin/$1}'
alias branchdelete="git branch -vv | grep -v '* ' | grep ': gone]' | awk '{print \$1}' | xargs git branch -D "
alias cb='fetch && branchcreate'
alias gb="git branch -vv"
alias gs="git status"
alias gp="git push origin @"
alias gf="git branch -vv | grep -v '* ' | grep '\[origin/' | awk '{print \$1}' | xargs -I {} git fetch origin {}:{}"
alias gpf="git push origin @ --force-with-lease"
alias gl="git log"
alias glo="git log --oneline"
function gld() {
  local branch="${1:-origin/develop}"
  git log --pretty=format:"- %h %s" --reverse "$(git show --format='%h' --no-patch "$branch")"..HEAD
}
function glm() {
  # 引数が指定されていればそのブランチを使い、なければ origin/master または origin/main を選択
  local branch="${1:-$(git rev-parse --verify origin/master >/dev/null 2>&1 && echo origin/master || echo origin/main)}"
  echo $branch
  git log --pretty=format:"- %h %s" --reverse "$(git show --format='%h' --no-patch "$branch")"..HEAD
}
alias gbu="git branch | grep '*' | awk '{print \$2}' | xargs -I {} git branch -u origin/{}"
alias fd="git fetch origin develop:develop"
alias fetch="git fetch --all --prune"
alias gclean="fetch && branchdelete && gf && git pull"
alias submoduleupdate="git submodule update --init --recursive"
alias checkouthead="git checkout @ ."
function commitall() {
    git add . && git commit "$@"
}
