import {
  ArrowRight,
  Check,
  CircleDollarSign,
  Eye,
  EyeOff,
  FileSearch,
  LockKeyhole,
  RefreshCw,
  Scale,
  ShieldCheck,
  Sparkles,
  UserRoundCheck,
} from 'lucide-react'
import { useState, type FormEvent } from 'react'
import { Navigate, useNavigate } from 'react-router-dom'
import { errorMessage } from '../api'
import { useAuth } from '../auth'
import { Button } from '../components/ui'
import { DEMO_ACCOUNTS, ROLE_META } from '../types'

const workflow = [
  {
    icon: FileSearch,
    step: '01',
    title: '汇聚证据与政策',
    detail: '读取订单、支付、账本与生效政策，引用到版本和章节。',
  },
  {
    icon: Scale,
    step: '02',
    title: '确定性风控与审批',
    detail: '金额、权限和不可逆动作由业务规则控制，方案变更即失效。',
  },
  {
    icon: CircleDollarSign,
    step: '03',
    title: '受控执行与对账',
    detail: '幂等提交退款，处理响应丢失、重复回调与人工补偿。',
  },
]

export function LoginPage() {
  const { status, session, login, retryBootstrap, error: bootstrapError } = useAuth()
  const navigate = useNavigate()
  const [email, setEmail] = useState('operator@payresolve.local')
  const [password, setPassword] = useState('demo123')
  const [showPassword, setShowPassword] = useState(false)
  const [submitting, setSubmitting] = useState(false)
  const [retrying, setRetrying] = useState(false)
  const [formError, setFormError] = useState('')

  if (status === 'authenticated' && session) return <Navigate to="/" replace />

  const chooseAccount = (nextEmail: string) => {
    setEmail(nextEmail)
    setPassword('demo123')
    setFormError('')
  }

  const handleSubmit = async (event: FormEvent) => {
    event.preventDefault()
    if (!email.trim() || !password) {
      setFormError('请输入账号和密码')
      return
    }
    setSubmitting(true)
    setFormError('')
    try {
      await login(email.trim(), password)
      navigate('/', { replace: true })
    } catch (error) {
      setFormError(errorMessage(error))
    } finally {
      setSubmitting(false)
    }
  }

  const retry = async () => {
    setRetrying(true)
    try {
      await retryBootstrap()
    } finally {
      setRetrying(false)
    }
  }

  const selectedRole = DEMO_ACCOUNTS.find((account) => account.email === email)?.role

  return (
    <div className="login-page">
      <section className="login-story" aria-label="产品介绍">
        <div className="login-story-grid" aria-hidden="true" />
        <div className="login-brand">
          <div className="brand-mark brand-mark-large" aria-hidden="true">
            <ShieldCheck size={27} />
          </div>
          <div>
            <div className="login-brand-name">PayResolve</div>
            <div className="login-brand-sub">Agent Operations Console</div>
          </div>
        </div>

        <div className="login-hero">
          <div className="login-kicker">
            <span className="kicker-line" />
            海外订阅售后支付 Agent
          </div>
          <h1>
            让每一笔资金动作
            <br />
            <span>有证据、有边界、可恢复。</span>
          </h1>
          <p>
            从客户诉求到政策检索、人工审批、幂等退款与对账闭环，
            在一个可追踪的本地演示环境中完成。
          </p>
        </div>

        <div className="login-workflow">
          {workflow.map((item) => {
            const Icon = item.icon
            return (
              <div className="login-workflow-item" key={item.step}>
                <div className="workflow-icon">
                  <Icon size={19} />
                </div>
                <div>
                  <div className="workflow-title">
                    <span>{item.step}</span>
                    {item.title}
                  </div>
                  <p>{item.detail}</p>
                </div>
              </div>
            )
          })}
        </div>

        <div className="login-truth-strip">
          <span>SYNTHETIC DATA</span>
          <span>LOCAL SIMULATOR</span>
          <span>NO REAL FUNDS</span>
        </div>
      </section>

      <main className="login-main">
        <div className="login-card">
          <div className="login-card-head">
            <div className="login-card-icon">
              <UserRoundCheck size={22} />
            </div>
            <div>
              <div className="eyebrow">LOCAL DEMO ACCESS</div>
              <h2>登录运营工作台</h2>
              <p>选择预置角色或输入本地演示账号。</p>
            </div>
          </div>

          {status === 'offline' && (
            <div className="offline-callout" role="alert">
              <div>
                <strong>后端离线</strong>
                <p>{bootstrapError || '本地 API 尚未启动，当前不会模拟登录状态。'}</p>
              </div>
              <Button
                variant="secondary"
                size="sm"
                icon={<RefreshCw size={15} />}
                loading={retrying}
                onClick={() => void retry()}
              >
                重新检测
              </Button>
            </div>
          )}

          <form onSubmit={(event) => void handleSubmit(event)} noValidate>
            <div className="field-group">
              <label htmlFor="login-email">演示账号</label>
              <div className="input-with-icon">
                <UserRoundCheck size={17} aria-hidden="true" />
                <input
                  id="login-email"
                  name="email"
                  type="email"
                  autoComplete="username"
                  value={email}
                  onChange={(event) => setEmail(event.target.value)}
                  aria-describedby="login-help"
                  disabled={submitting}
                />
              </div>
              <span id="login-help" className="field-help">
                {selectedRole
                  ? `${ROLE_META[selectedRole]?.label ?? selectedRole}：${ROLE_META[selectedRole]?.description ?? ''}`
                  : '使用预置本地账号登录，权限由服务端校验。'}
              </span>
            </div>

            <div className="field-group">
              <div className="label-row">
                <label htmlFor="login-password">登录密码</label>
                <span className="demo-password-hint">演示密码：demo123</span>
              </div>
              <div className="input-with-icon">
                <LockKeyhole size={17} aria-hidden="true" />
                <input
                  id="login-password"
                  name="password"
                  type={showPassword ? 'text' : 'password'}
                  autoComplete="current-password"
                  value={password}
                  onChange={(event) => setPassword(event.target.value)}
                  disabled={submitting}
                />
                <button
                  type="button"
                  className="input-action"
                  aria-label={showPassword ? '隐藏密码' : '显示密码'}
                  onClick={() => setShowPassword((visible) => !visible)}
                >
                  {showPassword ? <EyeOff size={17} /> : <Eye size={17} />}
                </button>
              </div>
            </div>

            {formError && (
              <div className="form-error" role="alert">
                {formError}
              </div>
            )}

            <Button
              type="submit"
              variant="primary"
              size="lg"
              className="login-submit"
              loading={submitting}
              iconRight={<ArrowRight size={17} />}
              disabled={status === 'checking'}
            >
              {status === 'checking' ? '正在检测本地会话' : '进入工作台'}
            </Button>
          </form>

          <div className="account-divider">
            <span>或选择预置角色</span>
          </div>

          <div className="account-grid" role="radiogroup" aria-label="预置演示账号">
            {DEMO_ACCOUNTS.map((account) => {
              const selected = email === account.email
              return (
                <button
                  type="button"
                  role="radio"
                  aria-checked={selected}
                  key={account.role}
                  className={`account-option${selected ? ' is-selected' : ''}`}
                  onClick={() => chooseAccount(account.email)}
                  disabled={submitting}
                >
                  <span className="account-option-icon">
                    {selected ? <Check size={15} /> : <Sparkles size={15} />}
                  </span>
                  <span>
                    <strong>{account.label}</strong>
                    <small>{account.description}</small>
                  </span>
                </button>
              )
            })}
          </div>

          <div className="login-footnote">
            <ShieldCheck size={14} aria-hidden="true" />
            所有客户、订单与交易均为合成数据；演示不产生真实扣款、申报或云端部署。
          </div>
        </div>
      </main>
    </div>
  )
}
