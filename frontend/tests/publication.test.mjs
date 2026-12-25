import {test} from "node:test";
import assert from "node:assert/strict";
import {publication} from "../src/pages/publication.ts";

test("event timeline escapes source content and supports Windows files",()=>{
 const md="# 企业｜项目\r\n\r\n2025年报回顾\r\n## 项目进展与建设证据\r\n| 2024 | <script> | 年报 |";
 const html=publication(md,"待复核");
 assert.ok(html.includes("&lt;script&gt;") && html.includes("2024"));
 assert.ok(!html.includes("<script>"));
});
test("missing quarters do not render a zero or a partial series",()=>{
 const md="# 企业｜点评\n2025年报回顾\n## 合并财务摘要\n|年度|2025|\n\n|季度|Q1|Q2|\n|营业收入|10|—|\n\n|年度|2025|";
 assert.ok(!publication(md,"").includes("<svg"));
 assert.ok(publication(md.replace("—","20"),"").includes("<svg"));
 assert.equal(publication("普通报告",""),"");
});
