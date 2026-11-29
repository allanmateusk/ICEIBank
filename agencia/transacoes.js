// Na raiz: node --env-file=.env agencia/transacoes.js [txId]
const token = process.env.TOKEN_INTERNO;
if (!token) {
  console.error("Defina TOKEN_INTERNO ou use --env-file=.env.");
  process.exit(1);
}
const filtro = process.argv[2];
async function consultar(id) {
  const base = process.env[`AGENCIA_${id}_URL`] || `http://127.0.0.1:${4000 + id + Number(process.env.OFFSET || 0)}`;
  const linhas = [`Agência ${id} (${base})`];
  try {
    const r = await fetch(`${base}/2pc/transacoes`, {
      headers: { "x-token-interno": token }, signal: AbortSignal.timeout(2000)
    });
    if (!r.ok) {
      linhas.push(`  HTTP ${r.status}`);
      process.exitCode = 1;
      return linhas;
    }
    const { coordenacoes, participacoes } = await r.json();
    for (const c of coordenacoes.filter(c => !filtro || c.txId === filtro)) {
      linhas.push(`  [coordenador] ${c.txId} ${c.estado} decisão=${c.decisao || "em aberto"}`);
    }
    for (const p of participacoes.filter(p => !filtro || p.txId === filtro)) {
      const { tipo, idConta, valor } = p.operacao;
      linhas.push(`  [participante] ${p.txId} ${tipo} conta=${idConta} valor=${valor} ${p.estado}`);
    }
    if (linhas.length === 1) linhas.push("  Nenhuma transação correspondente.");
  } catch {
    linhas.push("  Fora do ar ou sem resposta.");
    process.exitCode = 1;
  }
  return linhas;
}
Promise.all([0, 1, 2].map(consultar)).then(grupos => console.log(grupos.map(g => g.join("\n")).join("\n\n")));
