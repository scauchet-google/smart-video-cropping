import { Route, Routes } from "react-router-dom";
import { AppLayout } from "@/components/layout/AppLayout";
import { AuditDashboard } from "@/pages/AuditDashboard";
import { JobStatus } from "@/pages/JobStatus";
import { NewJob } from "@/pages/NewJob";
import { ResultComparison } from "@/pages/ResultComparison";

function App() {
	return (
		<AppLayout>
			<Routes>
				<Route
					path="/"
					element={
						<div className="max-w-5xl mx-auto space-y-6">
							<h1 className="text-3xl font-bold tracking-tight">Dashboard</h1>
							<p className="text-zinc-400">Welcome to the machine.</p>
						</div>
					}
				/>
				<Route path="/new" element={<NewJob />} />
				<Route path="/job/:jobId" element={<JobStatus />} />
				<Route path="/job/:jobId/audit" element={<AuditDashboard />} />
				<Route path="/job/:jobId/result" element={<ResultComparison />} />
			</Routes>
		</AppLayout>
	);
}

export default App;
