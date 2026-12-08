import { useEffect, useState } from 'react'
import { Sparkles, Mail, Settings as SettingsIcon, TrendingUp, Bookmark, Compass, LogOut, ShieldAlert } from 'lucide-react'
import type { User } from 'firebase/auth'
import { cn } from '@/lib/utils'
import { ThemeToggle } from '@/components/ThemeToggle'
import { Button } from '@/components/ui/button'
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert'
import { SettingsPage } from '@/features/settings/SettingsPage'
import { TrendingPage } from '@/features/trending/TrendingPage'
import { ReportsPage } from '@/features/reports/ReportsPage'
import { SavedPage } from '@/features/saved/SavedPage'
import { useHashRoute, type View } from '@/hooks/useHashRoute'
import { ContributePage } from '@/features/contribute/ContributePage'
import { api, type AuthStatus } from '@/lib/api'
import {
  isFirebaseConfigured,
  signInWithGoogle,
  signOutGoogle,
  subscribeAuthState,
} from '@/lib/firebase'

const NAV_ITEMS: { id: View; label: string; icon: typeof Sparkles }[] = [
  { id: 'contribute', label: 'Contribute', icon: Compass },
  { id: 'trending', label: 'Trending', icon: TrendingUp },
  { id: 'saved', label: 'Saved', icon: Bookmark },
  { id: 'reports', label: 'Reports', icon: Mail },
  { id: 'settings', label: 'Settings', icon: SettingsIcon },
]

function App() {
  const [view, navigate] = useHashRoute()
  const [authStatus, setAuthStatus] = useState<AuthStatus | null>(null)
  const [user, setUser] = useState<User | null>(null)
  const [authReady, setAuthReady] = useState(!isFirebaseConfigured)
  const [backendAuthorized, setBackendAuthorized] = useState<boolean | null>(null)
  const [authError, setAuthError] = useState<string | null>(null)
  const [signingIn, setSigningIn] = useState(false)

  useEffect(() => {
    let active = true
    api
      .getAuthStatus()
      .then((status) => {
        if (active) setAuthStatus(status)
      })
      .catch(() => {
        if (active) setAuthStatus({ mode: 'local', auth_required: isFirebaseConfigured })
      })
    return () => {
      active = false
    }
  }, [])

  useEffect(() => {
    if (!isFirebaseConfigured) return
    return subscribeAuthState((nextUser) => {
      setUser(nextUser)
      setAuthReady(true)
      setAuthError(null)
      if (!nextUser) {
        setBackendAuthorized(null)
      }
    })
  }, [])

  const needsAuth = Boolean(authStatus?.auth_required || isFirebaseConfigured)

  useEffect(() => {
    if (!needsAuth || !user) return
    let active = true
    setBackendAuthorized(null)
    api
      .getAuthMe()
      .then(() => {
        if (active) {
          setBackendAuthorized(true)
          setAuthError(null)
        }
      })
      .catch((err: Error) => {
        if (active) {
          setBackendAuthorized(false)
          setAuthError(err.message)
        }
      })
    return () => {
      active = false
    }
  }, [needsAuth, user])

  const handleGoogleSignIn = async () => {
    setSigningIn(true)
    setAuthError(null)
    try {
      await signInWithGoogle()
    } catch (err) {
      setAuthError((err as Error).message)
    } finally {
      setSigningIn(false)
    }
  }

  const handleSignOut = async () => {
    setAuthError(null)
    await signOutGoogle()
  }

  if (authStatus === null || (needsAuth && !authReady)) {
    return (
      <div className="flex min-h-svh items-center justify-center bg-background text-sm text-muted-foreground">
        Loading Informer…
      </div>
    )
  }

  if (needsAuth && !isFirebaseConfigured) {
    return (
      <div className="flex min-h-svh items-center justify-center bg-background px-4">
        <div className="w-full max-w-md space-y-4 rounded-xl border p-6">
          <Alert variant="destructive">
            <ShieldAlert className="size-4" />
            <AlertTitle>Firebase sign-in is not configured</AlertTitle>
            <AlertDescription>
              Set <code>VITE_FIREBASE_API_KEY</code>, <code>VITE_FIREBASE_AUTH_DOMAIN</code>,{' '}
              <code>VITE_FIREBASE_PROJECT_ID</code>, and <code>VITE_FIREBASE_APP_ID</code> in your
              Vercel environment variables and redeploy.
            </AlertDescription>
          </Alert>
        </div>
      </div>
    )
  }

  if (needsAuth && (!user || backendAuthorized === false)) {
    return (
      <div className="flex min-h-svh flex-col items-center justify-center bg-background px-4 text-foreground">
        <div className="w-full max-w-sm space-y-5 rounded-xl border bg-card p-6 shadow-sm">
          <div className="flex items-center gap-2.5">
            <div className="flex size-8 items-center justify-center rounded-lg bg-brand text-brand-foreground">
              <Sparkles className="size-4" />
            </div>
            <div>
              <h1 className="font-semibold tracking-tight">Informer</h1>
              <p className="text-xs text-muted-foreground">Private AI open-source contribution assistant</p>
            </div>
          </div>

          {authError && (
            <Alert variant="destructive">
              <ShieldAlert className="size-4" />
              <AlertTitle>Access denied</AlertTitle>
              <AlertDescription>{authError}</AlertDescription>
            </Alert>
          )}

          {user ? (
            <div className="space-y-3">
              <p className="text-sm text-muted-foreground">
                Signed in as <span className="font-medium text-foreground">{user.email}</span>.
              </p>
              <Button variant="outline" className="w-full" onClick={handleSignOut}>
                <LogOut className="mr-2 size-4" />
                Switch Google account
              </Button>
            </div>
          ) : (
            <Button className="w-full" onClick={handleGoogleSignIn} disabled={signingIn}>
              {signingIn ? 'Signing in…' : 'Continue with Google'}
            </Button>
          )}
        </div>
      </div>
    )
  }

  if (needsAuth && backendAuthorized === null) {
    return (
      <div className="flex min-h-svh items-center justify-center bg-background text-sm text-muted-foreground">
        Verifying session…
      </div>
    )
  }

  const serverless = authStatus.mode === 'vercel' || needsAuth

  return (
    <div className="flex min-h-svh flex-col bg-background text-foreground">
      <header className="sticky top-0 z-20 border-b bg-background/80 backdrop-blur-md">
        <div className="mx-auto flex min-h-16 w-full max-w-6xl flex-wrap items-center justify-between gap-2 px-4 py-2 sm:px-6">
          <div className="flex items-center gap-2">
            <div className="flex size-7 items-center justify-center rounded-lg bg-brand text-brand-foreground">
              <Sparkles className="size-4" />
            </div>
            <span className="font-semibold tracking-tight">Informer</span>
          </div>

          <nav className="flex items-center gap-1 rounded-full bg-muted/60 p-1">
            {NAV_ITEMS.map(({ id, label, icon: Icon }) => (
              <button
                key={id}
                onClick={() => navigate(id)}
                aria-label={label}
                aria-current={view === id ? 'page' : undefined}
                className={cn(
                  'flex min-h-11 cursor-pointer items-center gap-1.5 rounded-full px-3 py-1.5 text-sm font-medium transition-colors',
                  view === id
                    ? 'bg-brand-muted text-brand'
                    : 'text-muted-foreground hover:text-foreground',
                )}
              >
                <Icon className="size-4" />
                <span className="hidden sm:inline">{label}</span>
              </button>
            ))}
          </nav>

          <div className="flex items-center gap-2">
            {user && (
              <>
                <span className="hidden text-xs text-muted-foreground md:inline">{user.email}</span>
                <Button
                  variant="ghost"
                  size="icon"
                  onClick={handleSignOut}
                  aria-label="Sign out"
                  title="Sign out"
                >
                  <LogOut className="size-4" />
                </Button>
              </>
            )}
            <ThemeToggle />
          </div>
        </div>
      </header>

      <main className="mx-auto flex w-full max-w-6xl flex-1 flex-col">
        {view === 'contribute' && <ContributePage />}
        {view === 'trending' && <TrendingPage serverless={serverless} />}
        {view === 'saved' && <SavedPage />}
        {view === 'reports' && <ReportsPage />}
        {view === 'settings' && <SettingsPage />}
      </main>
    </div>
  )
}

export default App
