# FinBPO — preferências de trabalho

## Preferências do usuário
- Antecipar situações: ao corrigir um problema, generalizar a correção para todos os casos parecidos (outras seguradoras, outros tipos de pergunta da Central de decisões, dados/perguntas criados por versões antigas, reimportações), para o usuário não tratar o mesmo problema duas vezes. Toda correção deve também limpar sozinha o que ficou pendente da versão anterior (ex.: `app/services/revalidar.py`, migração de dados).
- Nada vai direto para produção: toda mudança é testada (pytest, Postgres e o app aberto no navegador) e enviada ao ramo
  `homologacao`; só vai para o `main` (Render e PC do usuário) depois que o usuário aprovar na homologação
  (`docs/HOMOLOGACAO.md`, `scripts/homologar.ps1`). Dizer sempre o que foi verificado e o que não foi.
- Automação que mexe em dados (baixa, conciliação, vínculo) deve ser conservadora: na dúvida, perguntar na Central de
  decisões em vez de decidir sozinha (ex.: débito só quita conta que vence em até 5 dias).
