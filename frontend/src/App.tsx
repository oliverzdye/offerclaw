import { Account } from './components/Account'
import { BrowserRouter, Navigate, Routes, Route } from 'react-router-dom'
import Layout from './components/Layout'
import Dashboard from './pages/dashboard/Dashboard'
import Review from './pages/Review'
import History from './pages/History'
import Config from './pages/Config'
import { StatsProvider } from './contexts/StatsContext'

function App() {
  return (
    <Account>{email => <StatsProvider>
      <BrowserRouter basename={import.meta.env.BASE_URL} future={{ v7_startTransition: true, v7_relativeSplatPath: true }}>
        <Routes>
          <Route path="/" element={<Layout email={email} />}>
            <Route index element={<Navigate to="/dashboard" replace />} />
            <Route path="dashboard" element={<Dashboard />} />
            <Route path="review" element={<Review />} />
            <Route path="history" element={<History />} />
            <Route path="config" element={<Config />} />
            <Route path="*" element={<Navigate to="/dashboard" replace />} />
          </Route>
        </Routes>
      </BrowserRouter>
    </StatsProvider>}</Account>
  )
}

export default App
