import { useId, useRef, useState } from 'react'
import { AlertCircle, Ban, ChevronDown, FileText, Loader2, SlidersHorizontal, ShieldCheck, Upload } from 'lucide-react'
import { cloud, isWhole, rangeError, singleChannel, type AppConfig, type Limits } from './model'
import { bossFallbackGreeting, bossGreetingRule, usesBossCommonGreeting } from '../../platforms'

type Field<T> = { value: T; change: (value: T) => void }
type Filter = AppConfig['filter']
type Apply = AppConfig['apply']

function WordList({ title, hint, value, change }: Field<string[]> & { title: string; hint: string }) {
  return <label className="block">
    <span className="label">{title}</span>
    <textarea rows={2} className="input" placeholder={hint} value={value.join('，')}
      onChange={event => change([event.target.value])} />
  </label>
}

function Numeric({ title, value, change, error }: Field<number> & { title: string; error: string }) {
  const errorId = useId()
  return <label className="block min-w-0">
    <span className="label">{title}</span>
    <input type="number" className="input" min={0} inputMode="numeric"
      value={Number.isFinite(value) ? value : ''} onChange={event => change(event.target.valueAsNumber)}
      aria-invalid={!!error} aria-describedby={error ? errorId : undefined} />
    {error && <span id={errorId} className="cfg-error">{error}</span>}
  </label>
}

function Range({ title, value, change, hint, unlimited = false }: Field<Limits> & {
  title: string; hint: string; unlimited?: boolean
}) {
  const hintId = useId()
  const error = rangeError(value, unlimited)
  const inverted = !!error && isWhole(value.min) && isWhole(value.max)
  const input = (key: keyof Limits, label: string) => <input aria-label={title + label} aria-describedby={hintId}
    className="input" type="number" min={0} inputMode="numeric" aria-invalid={inverted || !isWhole(value[key])}
    placeholder={label} value={Number.isFinite(value[key]) ? value[key] : ''}
    onChange={event => change({ ...value, [key]: event.target.valueAsNumber })} />
  return <fieldset className="min-w-0">
    <legend className="label">{title}</legend>
    <div className="flex items-center gap-3">
      {input('min', '下限')}<span className="cfg-hint">至</span>{input('max', '上限')}
    </div>
    <p className={error ? 'cfg-error' : 'cfg-hint mt-1.5'} id={hintId}>{error || hint}</p>
  </fieldset>
}

export function Filters({ value, change }: Field<Filter>) {
  const { keywords, blacklist } = value
  const words = (field: keyof Filter['keywords']) => (items: string[]) =>
    change({ ...value, keywords: { ...keywords, [field]: items } })
  const exclusions = (field: keyof Filter['blacklist']) => (items: string[]) =>
    change({ ...value, blacklist: { ...blacklist, [field]: items } })
  return <div className="cfg-columns">
    <section className="cfg-section">
      <div>
        <h2><SlidersHorizontal size={18} />匹配偏好</h2>
        <p className="cfg-hint mt-1.5">命中关键词可提高匹配分。多个词用逗号或换行分隔。</p>
      </div>
      <WordList title="核心关键词" hint="如 产品设计，用户研究" value={keywords.required} change={words('required')} />
      <WordList title="优先关键词" hint="如 海外业务，跨团队协作" value={keywords.preferred} change={words('preferred')} />
      <Range title="工作经验（年）" hint="符合年限要求的职位可获得加分。上限填 0 表示不限。" value={value.experience}
        change={experience => change({ ...value, experience })} unlimited />
      <WordList title="学历偏好（仅记录）" hint="如 本科，硕士" value={value.education}
        change={education => change({ ...value, education })} />
    </section>
    <section className="cfg-section">
      <div>
        <h2><Ban size={18} />排除条件</h2>
        <p className="cfg-hint mt-1.5">命中排除词的职位会被跳过。多个词用逗号或换行分隔。</p>
      </div>
      <Range title="期望月薪（千元）" hint="保留薪资有交集的职位，上限填 0 表示不限。设置下限后将跳过薪资未知的职位。" value={value.salary_range}
        change={salary_range => change({ ...value, salary_range })} unlimited />
      <WordList title="排除关键词" hint="匹配职位名称、公司或描述" value={keywords.exclude} change={words('exclude')} />
      <WordList title="排除公司" hint="填写公司名称或关键词" value={blacklist.companies} change={exclusions('companies')} />
      <WordList title="排除职位名称" hint="如 兼职，实习" value={blacklist.titles} change={exclusions('titles')} />
    </section>
  </div>
}

function Toggle({ title, hint, value, change }: Field<boolean> & { title: string; hint: string }) {
  const hintId = useId()
  return <label className="cfg-toggle">
    <input type="checkbox" className="checkbox" checked={value} aria-label={title} aria-describedby={hintId}
      onChange={event => change(event.target.checked)} />
    <span>
      <span className="font-medium">{title}</span>
      <span id={hintId} className="cfg-hint mt-1 block">{hint}</span>
    </span>
  </label>
}

type Resume = {
  upload: (file: File) => void
  uploading: boolean
  disabled: boolean
  uploadError: string
  uploaded: boolean
}

function ResumeField({ filename, upload, uploading, disabled, uploadError, uploaded }: Resume & { filename: string }) {
  const fileInput = useRef<HTMLInputElement>(null)
  return <div>
    <div className="cfg-file">
      <FileText size={21} className="text-[var(--accent-primary)]" />
      <div className="min-w-0 flex-1">
        <p className="truncate font-medium" title={filename}>{filename || '未上传简历'}</p>
        <p className="cfg-hint mt-1">PDF 或 Word，10 MB 以内</p>
      </div>
      <input type="file" aria-label="选择简历文件" accept=".pdf,.doc,.docx" className="hidden"
        ref={fileInput} onChange={event => {
          const file = event.target.files?.[0]
          if (file) upload(file)
          event.target.value = ''
        }} />
      <button className="btn btn-secondary btn-sm" disabled={disabled} onClick={() => fileInput.current?.click()}>
        {uploading ? <Loader2 className="animate-spin" size={16} /> : <Upload size={16} />}
        {uploading ? '上传中' : filename ? '更换' : '上传'}
      </button>
    </div>
    {uploadError ? <p className="cfg-error" role="alert">{uploadError}</p>
      : <p className={uploaded ? 'cfg-success mt-2' : 'cfg-hint mt-2'} role="status">
          {uploaded ? '简历上传成功，已保存到当前账号。' : '上传后立即保存到当前账号。'}
        </p>}
  </div>
}

export function Delivery({ value, change, saved, bossReview, ...resume }: Field<Apply> & Resume & { saved: Apply; bossReview: boolean }) {
  const { ai, dry_run, require_confirmation, greeting, auto_greet } = value
  const patch = (next: Partial<Apply>) => change({ ...value, ...next })
  const [advanced, setAdvanced] = useState(false)
  const invalidLength = !isWhole(ai.max_message_length) || ai.max_message_length < 1
  const modeChanged = dry_run !== saved.dry_run
  const reviewChanged = require_confirmation !== saved.require_confirmation
  const modeHint = cloud ? '当前工作台不能启动任务或发送消息。'
    : dry_run ? modeChanged
      ? '保存后，当前任务后续的职位也将改为模拟。已经开始的发送无法撤回。'
      : '模拟时不会发送消息或简历。'
    : modeChanged ? '保存后，新任务可真实投递。正在模拟的任务仍会保持模拟。'
    : singleChannel ? '当前为真实投递，可能向招聘方发送消息或简历。'
    : '当前为真实投递。BS 发出模板招呼语即算投递成功，不发送简历。LP 可能向招聘方发送消息或简历。'
  return <div className="cfg-columns">
    <section className="cfg-section">
      <h2><ShieldCheck size={19} />投递方式</h2>
      <div className="grid gap-4">
        <Toggle title="模拟投递" value={dry_run} change={dry_run => patch({ dry_run })}
          hint={modeHint} />
        <Toggle title="投递前先确认" value={require_confirmation} change={require_confirmation => patch({ require_confirmation })}
          hint={require_confirmation ? '匹配结果进入待确认列表，由你选择后再投递。'
            : bossReview ? 'LP 匹配后自动投递，BS 仍需确认。' : '匹配成功后自动投递，无需逐项确认。'} />
        {!cloud && (modeChanged || reviewChanged) && <p className="cfg-risk" role="status">
          <AlertCircle size={16} />投递方式尚未生效。已保存的设置为{saved.dry_run ? '模拟投递' : '真实投递'} · {saved.require_confirmation ? '投递前先确认' : bossReview ? 'LP 自动投递，BS 先确认' : '自动投递'}。
        </p>}
        {!cloud && !dry_run && !require_confirmation && <p className="cfg-risk">
          <AlertCircle size={16} />{bossReview ? 'LP 任务' : '任务'}启动后可能直接发送，请先检查简历和招呼语。
        </p>}
      </div>
      <div className="cfg-rule" />
      <div className="grid grid-cols-2 gap-4">
        <Numeric title="每日投递上限" value={value.daily_limit} error={isWhole(value.daily_limit) ? '' : '请填写非负整数'}
          change={daily_limit => patch({ daily_limit })} />
        <Numeric title="最低匹配分" value={value.min_score}
          error={isWhole(value.min_score) && value.min_score <= 100 ? '' : '请填写 0 至 100 的整数'}
          change={min_score => patch({ min_score })} />
      </div>
      <p className="cfg-hint -mt-3">每日上限{singleChannel ? '' : '按平台分别统计，'}填 0 使用平台默认值。未对照简历时初评最高 75 分，已对照简历但缺少职位描述时最高 85 分。</p>
      <Range title="投递间隔（秒）" hint={singleChannel ? '每次投递后，在该范围内等待一段时间。' : 'BS 有独立的间隔和频率限制。'}
        value={value.delay_between} change={delay_between => patch({ delay_between })} />
    </section>
    <section className="cfg-section">
      <h2><FileText size={18} />简历与招呼语</h2>
      <p className="cfg-hint">{!cloud && '上传后会在本地重新评估待确认岗位。'}建议使用可复制文字的 PDF 或 DOCX，便于识别项目和技能。</p>
      <ResumeField filename={value.resume_file?.replace(/^[a-f0-9]{32}_/, '')} {...resume} />
      <div>
        <label className="block">
          <span className="label">固定招呼语</span>
          <textarea className="input" rows={4} placeholder="您好，我对这个职位很感兴趣。" value={greeting}
            onChange={event => patch({ greeting: event.target.value })} />
        </label>
        {singleChannel ? <p className="cfg-hint mt-1.5">已确认的招呼语优先，其次使用固定内容。留空则使用默认或自动生成的招呼语。</p> : <>
          <p className="cfg-hint mt-1.5">{bossGreetingRule}</p>
          {usesBossCommonGreeting(greeting) && (value.boss_saved_greeting
            ? <p className="cfg-hint mt-1.5 break-words">BS 已选常用语（投递时自动发送）<br />{value.boss_saved_greeting}</p>
            : <p className="cfg-hint mt-1.5">BS 备用招呼语为「{bossFallbackGreeting}」</p>)}
          <p className="cfg-hint mt-1.5">LP 优先使用已确认的招呼语，其次使用固定内容。留空时使用默认或自动生成的招呼语。</p>
        </>}
        {(singleChannel ? !value.resume_file : !usesBossCommonGreeting(greeting)) && /附件简历|简历附件/.test(greeting) && <p role="status" className="cfg-risk mt-2">
          <AlertCircle size={16} />{singleChannel ? '招呼语里提到了简历附件，请先上传简历或修改招呼语。'
            : 'BS 不会发送简历附件，请核对招呼语中提及附件的内容。'}
        </p>}
      </div>
      <div>
        <button className="cfg-disclosure" aria-expanded={advanced || invalidLength} aria-controls="cfg-ai"
          onClick={() => setAdvanced(!advanced)}>
          <span>{singleChannel ? '' : 'LP '}自动生成招呼语</span>
          <span className="cfg-hint ml-auto">{greeting.trim() ? '优先使用固定内容' : ai.enabled && auto_greet ? '已开启' : '已关闭'}</span>
          <ChevronDown size={16} className={advanced || invalidLength ? 'rotate-180' : ''} />
        </button>
        <div id="cfg-ai" hidden={!advanced && !invalidLength}>
          <div className="grid gap-4 pt-4">
            <Toggle title="启用 AI 辅助" hint="可选。生成时会将职位信息与已提供的个人资料提交给 AI 服务。关闭后仍可投递。"
              value={ai.enabled} change={enabled => patch({ ai: { ...ai, enabled } })} />
            <Toggle title="自动生成文案" value={auto_greet} change={auto_greet => patch({ auto_greet })}
              hint={singleChannel ? '同时开启两项且固定招呼语留空时，才会尝试自动生成。关闭后仍会发送消息。'
                : '仅用于 LP 生成招呼语。BS 会自动发送已确认的模板，无需开启此项。'} />
            {(ai.enabled || invalidLength) && <Numeric title="自动生成字数上限" value={ai.max_message_length}
              error={invalidLength ? '请填写正整数' : ''}
              change={max_message_length => patch({ ai: { ...ai, max_message_length } })} />}
          </div>
        </div>
      </div>
    </section>
  </div>
}
