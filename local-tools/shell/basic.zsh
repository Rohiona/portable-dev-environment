# シェルの基本：短縮と、コマンドの履歴の設定

alias ll="ls -la"
alias reloadzsh="source ~/.zshrc"

# history
HISTFILE=$HOME/.zsh-history
HISTSIZE=100000
SAVEHIST=1000000

# share .zshhistory
setopt inc_append_history
setopt share_history
