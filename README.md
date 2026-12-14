# ONT Manager v1.1

Sistema local de controle de estoque de ONTs para administradores e técnicos, feito com Python e SQLite.

A versão 1.1 inclui busca por modelo, histórico filtrado por operação em páginas de 25 registros, confirmações de ações e ajustes para telas de celular.

## Acesso pelo 4G

Com o Tailscale conectado no Windows e no celular à mesma rede privada, entre como administrador no PC e abra **Administração → Acesso pelo 4G → Ativar pela VPN**. Aguarde alguns segundos, atualize o painel e use o endereço exibido no celular. Mantenha o PC ligado e o ONT Manager em execução.

## Executar no Windows

Com Python 3.13 instalado e disponível no terminal, abra `Iniciar.cmd`. O sistema abre em `http://127.0.0.1:8765/`. No primeiro acesso, crie o administrador. Os próximos usuários podem ser cadastrados no painel de administração.

## Estoque

O administrador cadastra modelos, registra entradas, define o estoque mínimo e corrige movimentações. Técnicos registram retiradas imediatas e devoluções. O painel mostra o saldo por modelo e os alertas de estoque baixo. Modelos com histórico podem ser arquivados e restaurados.

Na execução pelo código-fonte, o estoque fica em `dados/estoque.db`. Os backups manuais e automáticos ficam em `dados/backups/`.
