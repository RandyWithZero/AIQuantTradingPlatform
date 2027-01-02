import {books,compare} from './compare.mjs'

const paths = {first:'First run',second:'Second run',resumed:'After restart',report:'Displayed report'}

export function Comparison({data,t,route,mode,cost,grid,tiered}) {
  const pair = tiered ? grid[cost] : grid
  return <aside className="replay-check" aria-live="polite">
    <strong>{t('Replay comparison')} · {cost}×</strong>
    {cost !== 1 ? <p>{t('Not compared at this cost')}</p> : data === null ? <p>{t('Not run')}</p> : <>
      <p>{t('Two fresh runs and one restart after close')}</p>
      <div>{books.map(book => {
        const result = compare(data,route,mode,book,cost,pair?.[book] ?? null)
        return <div key={book} data-book={book} data-check={result.state}>
          <b>{t(book === 'strategy' ? 'Strategy' : 'Buy & hold')}</b>
          <span>{result.state === 'match' ? t('All 9 points match')
            : result.state === 'diff' ? t('First difference') : t('No complete result')}</span>
          {result.point && <small>{t(paths[result.path])} · {result.point} · {result.field}</small>}
        </div>
      })}</div>
      {mode === 'gap' && <p>{t('Point 5: MISSING quote, equity NA')}</p>}
    </>}
  </aside>
}
