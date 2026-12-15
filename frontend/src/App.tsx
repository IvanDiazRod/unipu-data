
import { Routes, Route } from "react-router";

import MainLayout from "./layouts/MainLayout";

import HomePage from "./pages/HomePage";
import DatasetsPage from "./pages/DatasetsPage";
import LoginPage from "./pages/LoginPage";
import CreateDatasetPage from "./pages/CreateDatasetPage";
import NotFoundPage from "./pages/NotFoundPage";

import RequireAuth from "./components/auth/RequireAuth";

function App() {
  return (
    <Routes>
      <Route element={<MainLayout />}>

        <Route index element={<HomePage />} />

        <Route path="datasets" element={<DatasetsPage />} />

        <Route path="login" element={<LoginPage />} />

        <Route element={<RequireAuth />}>
          <Route
            path="datasets/new"
            element={<CreateDatasetPage />}
          />
        </Route>

        <Route path="*" element={<NotFoundPage />} />

      </Route>
    </Routes>
  );
}

export default App;