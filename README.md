# Inventário de clientes wireless — Cisco Catalyst 9800

Script Python para consultar clientes conectados a uma ou mais controladoras Cisco Catalyst 9800 por SSH e gerar relatórios CSV com os atributos disponibilizados pelo Device Classifier. O objetivo é ajudar na identificação das versões de driver wireless presentes no ambiente.

> **Valide o significado dos campos na sua WLC.** O script coleta o campo `Software Version`, mas ainda é necessário confirmar se ele representa a versão do driver wireless para os endpoints e a versão do IOS XE usados no seu ambiente. Da mesma forma, `Hardware Model` não deve ser assumido como modelo do adaptador sem validação. O script não consulta diretamente o sistema operacional dos endpoints.

## Como funciona

1. Solicita as WLCs e as credenciais SSH no terminal.
2. Lista os clientes conectados em cada controladora.
3. Consulta os atributos de cada MAC no Device Classifier.
4. Deduplica os clientes por MAC e gera inventário, resumo e histórico em CSV.

Os comandos enviados são:

```text
terminal length 0
show wireless client summary
show device classifier mac-address <mac> detail
```

Os comandos `show` consultam informações; `terminal length 0` ajusta a paginação da sessão. A coleta não altera a configuração da WLC.

## Pré-requisitos

- Python 3.10 ou superior e acesso à dependência indicada em `requirements.txt`.
- Acesso SSH às WLCs, na porta 22, e privilégios para executar os comandos acima.
- Disponibilidade dos comandos na versão do IOS XE utilizada.
- Atributos disponíveis no Device Classifier para os clientes consultados. A disponibilidade pode depender das capacidades e configurações do ambiente e do endpoint.

## Instalação

Clone o repositório e acesse sua pasta. No Windows, usando PowerShell:

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

No Linux ou macOS:

```bash
python3 -m venv .venv
./.venv/bin/python -m pip install -r requirements.txt
```

Os exemplos seguintes usam Windows. No Linux ou macOS, substitua `.\.venv\Scripts\python.exe` por `./.venv/bin/python` e `.\collect_drivers.py` por `./collect_drivers.py`.

## Execução

Comece com uma amostra de até cinco clientes por WLC:

```powershell
.\.venv\Scripts\python.exe .\collect_drivers.py --max-clients 5
```

Para consultar todos os clientes identificados:

```powershell
.\.venv\Scripts\python.exe .\collect_drivers.py
```

Informe os endereços IP ou nomes DNS das WLCs separados por vírgulas, o usuário, a senha SSH e, se necessária, a senha enable. As mesmas credenciais são usadas para todas as WLCs na execução; para credenciais diferentes, execute o script separadamente. As senhas são solicitadas sem exibição no terminal e não são gravadas pelo script.

Para consultar até duas WLCs em paralelo:

```powershell
.\.venv\Scripts\python.exe .\collect_drivers.py --wlc-workers 2
```

Para ver todas as opções:

```powershell
.\.venv\Scripts\python.exe .\collect_drivers.py --help
```

| Opção | Finalidade |
| --- | --- |
| `--max-clients N` | Limita a N clientes por WLC; útil para testes. |
| `--wlc-workers N` | Limita a N o número de WLCs consultadas em paralelo; padrão: 1. |
| `--output-dir CAMINHO` | Altera a pasta de relatórios; padrão: `reports`. |
| `--history-file CAMINHO` | Altera o caminho do histórico; padrão: `history/wireless_clients_history.csv`. |
| `--no-history` | Não atualiza o histórico nessa execução. |
| `--log-level NIVEL` | Define `DEBUG`, `INFO`, `WARNING` ou `ERROR`; padrão: `INFO`. |

Os clientes são consultados sequencialmente dentro de cada WLC. O tempo de execução aumenta conforme a quantidade de clientes e o tempo de resposta da controladora.

## Relatórios

Por padrão, os arquivos são gerados na pasta `reports/`:

| Arquivo | Conteúdo |
| --- | --- |
| `wireless_clients_inventory.csv` | Inventário da execução atual, com uma linha por MAC. |
| `wireless_drivers_summary.csv` | Contagem e percentual por fabricante, modelo, versão de software, sistema operacional e status. |
| Arquivos equivalentes com timestamp | Cópias dos dois relatórios com a data e hora de início da execução em UTC. |
| `wlc_failures_<timestamp>.csv` | Falhas por WLC, criado quando ocorre alguma falha de coleta da controladora. |

O inventário inclui MAC, WLCs, horário de coleta em UTC, fabricante, modelo, versão de software, sistema operacional, tipo, nome, status e erro de coleta. Os CSVs usam UTF-8 com BOM para facilitar a abertura no Excel.

Quando um MAC aparece em mais de uma WLC, o script mantém o registro com mais campos preenchidos e agrega as WLCs. Esse critério não combina todos os atributos dos registros encontrados.

O arquivo `history/wireless_clients_history.csv` mantém a primeira e a última vez em que cada MAC foi observado. Valores `Unknown` em uma nova coleta não apagam os valores conhecidos anteriormente; portanto, os dados preservados podem ser antigos. A pasta `logs/` contém os registros operacionais. Se `--output-dir` for alterado, os logs são gravados em uma pasta `logs` ao lado da pasta de relatórios escolhida.

## Limitações e diagnóstico

- A lista de clientes é uma fotografia do momento da consulta. Clientes desconectados podem aparecer somente no histórico de execuções anteriores.
- O resultado `Unknown` indica que o padrão de campo esperado não foi encontrado ou que o valor estava vazio. Confira a saída original da WLC; isso também pode ocorrer se os nomes dos campos forem diferentes dos esperados pelo script.
- `Collected` indica que ao menos um dos campos de fabricante, modelo, versão de software ou sistema operacional foi preenchido. Isso não confirma que a versão de driver esteja disponível.
- Uma falha na consulta de um cliente é registrada no inventário como `Collection error`; uma falha de WLC é registrada no arquivo de falhas. Saídas de erro da CLI podem precisar de validação manual.
- A descoberta usa uma expressão regular sobre a saída completa do comando de resumo. Confira, em sua versão da WLC, se os MACs identificados correspondem aos clientes desejados.
- O histórico é associado ao MAC; endereços MAC aleatórios ou alterados podem representar um mesmo equipamento como registros distintos.
- A execução é interativa. Para agendamento sem intervenção, seria necessário adaptar a autenticação e o tratamento seguro das credenciais.

Para validar os dados, compare a saída do comando de detalhe de um cliente com a versão informada pelo sistema operacional desse mesmo endpoint. Ao compartilhar saídas para diagnóstico, remova ou anonimize endereços MAC, nomes de dispositivos e outras informações sensíveis.

O processo retorna código `0` quando nenhuma WLC apresenta falha geral, `1` se alguma WLC falhar e `2` para argumentos inválidos ou entrada cancelada. Um retorno `0` não garante que todos os campos tenham sido preenchidos ou que não existam erros individuais de clientes.

## Segurança dos arquivos

Os relatórios, o histórico e os logs podem conter dados de infraestrutura e identificação dos clientes. Eles são ignorados pelo Git nos caminhos padrão; revise os arquivos antes de publicá-los. Caminhos personalizados de saída precisam ser protegidos ou adicionados ao `.gitignore` separadamente.
