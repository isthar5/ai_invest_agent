import React from "react";
import ReactDOM from "react-dom/client";
import { BrowserRouter, Navigate, Route, Routes } from "react-router-dom";
import App from "./App";

const Industry = React.lazy(() => import("./pages/Industry"));
const Studio = React.lazy(() => import("./pages/Studio"));
const Workspace = React.lazy(() => import("./pages/Workspace"));
import "./index.css";

ReactDOM.createRoot(document.getElementById("root") as HTMLElement).render(
  <React.StrictMode>
    <BrowserRouter>
      <Routes>
        <Route
          path="/industry"
          element={
            <React.Suspense fallback="加载化工数据…">
              <Industry />
            </React.Suspense>
          }
        />
        <Route
          path="/studio"
          element={
            <React.Suspense fallback="加载投研工作台…">
              <Studio />
            </React.Suspense>
          }
        />
        <Route path="/" element={<App />} />
        <Route
          path="/reports"
          element={
            <React.Suspense fallback={<p>正在加载研究工作空间…</p>}>
              <Workspace />
            </React.Suspense>
          }
        />
        <Route path="*" element={<Navigate to="/" replace />} />
      </Routes>
    </BrowserRouter>
  </React.StrictMode>,
);
