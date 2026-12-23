import { Navigate, Route, Routes, useParams } from "react-router-dom";
import { ErrorBoundary } from "@/components/common/ErrorBoundary";
import { AppLayout } from "@/components/layout/AppLayout";
import { NewJobPage } from "@/pages/NewJobPage";
import { NotFoundPage } from "@/pages/NotFoundPage";
import { ProjectsDashboard } from "@/pages/ProjectsDashboard";
import { ReframeStudioPage } from "@/pages/ReframeStudioPage";

function LegacyJobRedirect() {
  const { jobId } = useParams<{ jobId: string }>();
  return <Navigate to={jobId ? `/job/${jobId}` : "/"} replace />;
}

export function App() {
  return (
    <ErrorBoundary>
      <AppLayout>
        <Routes>
          <Route path="/" element={<ProjectsDashboard />} />
          <Route path="/new" element={<NewJobPage />} />
          <Route path="/job/:jobId" element={<ReframeStudioPage />} />
          <Route path="/job/:jobId/audit" element={<LegacyJobRedirect />} />
          <Route path="/job/:jobId/result" element={<LegacyJobRedirect />} />
          <Route path="*" element={<NotFoundPage />} />
        </Routes>
      </AppLayout>
    </ErrorBoundary>
  );
}

export default App;
