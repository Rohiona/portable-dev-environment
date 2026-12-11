# peco で選ぶ：Ctrl+R で履歴、Ctrl+E で最近のフォルダ、b でブランチ、d で docker のコンテナ
# peco と coreutils（tac）が要る。履歴の設定は basic.zsh にある。

alias d='docker exec -it `docker ps | (read -r; printf "%s\n" "$REPLY"; sort -k 2 ) | peco | cut -d" " -f 1` sh'
alias b="git branch -vv | grep -v '* ' | peco | awk '{print \$1}' | xargs git checkout && git pull"

function peco-history-selection() {
    BUFFER=`history -n 1 | tac  | awk '!a[$0]++' | peco`
    CURSOR=$#BUFFER
    zle reset-prompt
}

zle -N peco-history-selection
bindkey '^R' peco-history-selection

# cdr
if [[ -n $(echo ${^fpath}/chpwd_recent_dirs(N)) && -n $(echo ${^fpath}/cdr(N)) ]]; then
    mkdir -p $HOME/.cache/shell/
    mkdir -p $HOME/.cache/
    touch $HOME/.cache/chpwd-recent-dirs
    autoload -Uz chpwd_recent_dirs cdr add-zsh-hook
    add-zsh-hook chpwd chpwd_recent_dirs
    zstyle ':completion:*' recent-dirs-insert both
    zstyle ':chpwd:*' recent-dirs-default true
    zstyle ':chpwd:*' recent-dirs-max 1000
    zstyle ':chpwd:*' recent-dirs-file "$HOME/.cache/chpwd-recent-dirs"
fi

function peco-cdr () {
    local selected_dir=$(cdr -l | awk '{ print $2 }' | peco)
    if [ -n "$selected_dir" ]; then
        BUFFER="cd ${selected_dir}"
        zle accept-line
    fi
}
zle -N peco-cdr
bindkey '^E' peco-cdr
