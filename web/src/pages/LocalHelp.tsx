import { Link } from 'react-router';
export default function LocalHelp() {
  return <main style={{maxWidth: 850, margin: '0 auto', padding: '48px 24px', lineHeight: 1.9}}>
    <Link to="/">返回工作台</Link>
    <h1>使用说明</h1>
    <h2>研究一家公司</h2><p>点输入框旁的“公司研究”，填公司和截止日。首次使用要填姓名和邮箱，这是 SEC 对访问者的要求，只存在服务端。完成后在结果卡上看报告、下载 Excel；卡片菜单里可以用新数据复核、从失败处继续、生成备忘录。</p>
    <h2>其他任务</h2><p>直接说目标即可。问“要不要买某只美股”会得到投资讨论，可以选快速判断、正反讨论，或两个都跑。复杂任务会分给几个成员，进展和问答显示在任务面板里，你可以随时插话。</p>
    <h2>模拟账户</h2><p>使用真实行情和虚拟资金，不连接券商。下单额度和每天自动运行的费用上限在页面上改，只有你能改。</p>
    <h2>文件和隐私</h2><p>报告、数据和脚本保存在工作区里。工作区的代码能访问同一台计算机上你的其他文件，敏感任务请单独建一台计算机。数据源的状态和本月用量在“设置 → 账户”里。</p>
    <h2>更多</h2><p>安装和配置见仓库根目录的 README.md，系统怎么运转见 docs/ARCHITECTURE.md，命令行见 cli/README.md。</p>
    <a href="/legal" target="_blank" rel="noopener noreferrer">查看许可说明</a>
  </main>;
}
