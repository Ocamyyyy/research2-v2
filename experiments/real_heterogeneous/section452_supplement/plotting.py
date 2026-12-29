"""Exactly four paper figures; Microsoft YaHei, frozen palette, 600 dpi/PDF/CSV."""
from pathlib import Path

PALETTE=dict(ivory='#F4F1DE',terracotta='#DF7A5E',navy='#3C405B',sage='#82B29A',gold='#F2CC8E')
METHOD_COLORS={'QHA':PALETTE['navy'],'RANDOM':PALETTE['terracotta'],'LLH_ONLY':PALETTE['sage']}
LABELS={'QHA':'QHA','RANDOM':'Random','LLH_ONLY':'LLH-only','TIME_FIRST':'TIME_FIRST'}
COMP_LABELS={'CPU':'CPU计算','NPU_PL':'NPU配套PL','RM_RESIDENT':'RM驻留','RM_DYNAMIC':'RM执行动态增量','FPGA_REC':'FPGA重配置'}
COMP_COLORS=[PALETTE[k] for k in ('terracotta','navy','sage','gold','ivory')]


def jitter(n,width=.14):
    return [0.] if n==1 else [-width+2*width*i/(n-1) for i in range(n)]


def configure():
    import matplotlib
    matplotlib.use('Agg')
    from matplotlib import font_manager
    import matplotlib.pyplot as plt
    font_manager.findfont(font_manager.FontProperties(family=['Microsoft YaHei']),fallback_to_default=False)
    plt.rcParams.update({'font.family':['Microsoft YaHei'],'font.size':10,'axes.labelsize':11,
        'legend.fontsize':9,'pdf.fonttype':42,'ps.fonttype':42,'axes.unicode_minus':False,
        'axes.spines.top':False,'axes.spines.right':False,'savefig.dpi':600})


def plot(output,c):
    import pandas as pd
    import numpy as np
    configure()
    import matplotlib.pyplot as plt
    from matplotlib.patches import Patch
    from matplotlib.lines import Line2D
    from .analysis import COMPONENTS
    from .runner import read
    output=Path(output);folder=output/'figures';folder.mkdir(exist_ok=True)
    runs=pd.read_csv(output/'runs.csv');stats=pd.read_csv(output/'statistics.csv')
    curves=pd.read_csv(output/'convergence_statistics.csv');comps=pd.read_csv(output/'power_components.csv')
    baseline=pd.read_csv(output/'baseline.csv').iloc[0];summary=read(output/'summary.json')
    preview=summary['status']!='COMPLETE_30_OF_30'
    banner='【未补齐预览，非10次正式结论】' if preview else '每算法10次独立搜索；配对Search Seed'

    def store(fig,stem,note,source,top=.98):
        fig.text(.5,.012,banner+'\n'+note,ha='center',va='bottom',fontsize=8)
        fig.tight_layout(rect=(0,.13,1,top))
        fig.savefig(folder/f'{stem}.jpg',dpi=600,bbox_inches='tight',pil_kwargs={'quality':95})
        fig.savefig(folder/f'{stem}.pdf',bbox_inches='tight')
        plt.close(fig);source.to_csv(folder/f'{stem}.csv',index=False,encoding='utf-8-sig')

    fig,ax=plt.subplots(figsize=(7.4,3.8))
    for method in c['methods']:
        g=curves[curves.method==method]
        if g.empty:continue
        x=g.unique_index.to_numpy();y=g['mean'].to_numpy();sd=g['std'].to_numpy()
        n=int(g.n.iloc[0]);color=METHOD_COLORS[method]
        ax.plot(x,y,color=color,lw=1.8,label=f'{LABELS[method]}（n={n}/10）')
        if n>=2:ax.fill_between(x,y-sd,y+sd,color=color,alpha=.17,linewidth=0)
    ax.set(xlabel='已评价唯一候选数',ylabel='当前最优Hard功率安全上界 / mW',xlim=(1,384))
    ax.grid(alpha=.2);ax.legend(frameon=False)
    store(fig,'图01_平均收敛与标准差','阴影为样本标准差（ddof=1），不是置信区间；按唯一候选1–384对齐。',curves)

    fig,ax=plt.subplots(figsize=(7.2,3.8));positions=[];arrays=[];labels=[]
    for i,method in enumerate(c['methods'],1):
        group=runs[runs.method==method].sort_values('seed')
        if group.empty:continue
        positions.append(i);arrays.append(group.upper_mw.to_numpy());labels.append(f'{LABELS[method]}\nn={len(group)}/10')
    box=ax.boxplot(arrays,positions=positions,patch_artist=True,showfliers=False,widths=.48)
    for patch,i in zip(box['boxes'],positions):patch.set(facecolor=METHOD_COLORS[c['methods'][i-1]],alpha=.3)
    for i in positions:
        method=c['methods'][i-1];group=runs[runs.method==method].sort_values('seed')
        ax.scatter(np.array(jitter(len(group)))+i,group.upper_mw,color=METHOD_COLORS[method],s=28,zorder=3)
    ax.axhline(baseline.upper_mw,color=PALETTE['gold'],ls=':',lw=1.4,label='TIME_FIRST上界')
    ax.set_xticks(positions,labels);ax.set_ylabel('最终训练安全上界 / mW');ax.grid(axis='y',alpha=.2);ax.legend(frameon=False)
    store(fig,'图02_最终优化结果分布','散点包含全部已完成样本；箱体为四分位区间；不是长期EXACT功率分布。',runs)

    fig,ax=plt.subplots(figsize=(7.4,3.8))
    for i,method in enumerate(c['methods'],1):
        group=runs[runs.method==method].sort_values('seed')
        if group.empty:continue
        x=np.array(jitter(len(group)))+i
        ax.vlines(x,group.lower_mw,group.upper_mw,color=METHOD_COLORS[method],alpha=.5,lw=1.2)
        ax.scatter(x,group.lower_mw,color=METHOD_COLORS[method],s=12,marker='_')
        ax.scatter(x,group.upper_mw,color=METHOD_COLORS[method],s=12,marker='_')
        ax.vlines(i,group.lower_mw.mean(),group.upper_mw.mean(),color='black',lw=3)
        ax.scatter([i,i],[group.lower_mw.mean(),group.upper_mw.mean()],color='black',marker='D',s=20)
    ax.vlines(4,baseline.lower_mw,baseline.upper_mw,color=PALETTE['gold'],lw=3)
    ax.scatter([4,4],[baseline.lower_mw,baseline.upper_mw],color=PALETTE['gold'],marker='D',s=30)
    ax.set_xticks([1,2,3,4],[LABELS[m] for m in c['methods']]+['TIME_FIRST'])
    ax.set_ylabel('Hard长期功率安全界 / mW');ax.grid(axis='y',alpha=.2)
    ax.legend(handles=[Line2D([0],[0],color='black',lw=3,label='样本平均上下界（统计汇总）')],frameon=False)
    source=pd.concat([runs,pd.DataFrame([dict(method='TIME_FIRST',seed=0,lower_mw=baseline.lower_mw,upper_mw=baseline.upper_mw)])],ignore_index=True)
    store(fig,'图03_长期功率上下界','细线为各映射安全界；粗线为样本均值区间，不作为某个新映射的安全界或置信区间。',source)

    fig,axes=plt.subplots(1,2,figsize=(11.5,4.3));groups=['TIME_FIRST',*c['methods']]
    bottom=np.zeros(4);source=comps.copy()
    score_by_pair={(r.method,int(r.seed)):r.upper_mw for _,r in runs.iterrows()}
    source['final_training_upper_mw']=[baseline.upper_mw if r.method=='TIME_FIRST' else score_by_pair[(r.method,int(r.seed))] for _,r in source.iterrows()]
    for component,color in zip(COMPONENTS,COMP_COLORS):
        vals=[comps[(comps.method==m)&(comps.component==component)].upper_mw.mean() for m in groups]
        axes[0].bar(range(4),vals,bottom=bottom,color=color,edgecolor='white' if component!='FPGA_REC' else '#888888',linewidth=.4)
        bottom+=np.array(vals)
    objectives=[baseline.upper_mw,*[runs[runs.method==m].upper_mw.mean() for m in c['methods']]]
    axes[0].scatter(range(4),objectives,marker='D',color='black',s=24,zorder=4)
    axes[0].set_xticks(range(4),[LABELS[m] for m in groups],rotation=12)
    axes[0].set(ylabel='可加分项功率上界 / mW',title='分项上界堆叠（黑点：最终训练上界）')
    fig.legend(handles=[Patch(facecolor=color,edgecolor='#999999',label=COMP_LABELS[k]) for k,color in zip(COMPONENTS,COMP_COLORS)],
        fontsize=8,frameon=False,loc='upper center',bbox_to_anchor=(.27,.98),ncol=3)
    for i,method in enumerate(c['methods']):
        vals=[comps[(comps.method==method)&(comps.component==k)].upper_delta_vs_baseline_mw.mean() for k in COMPONENTS]
        axes[1].bar(np.arange(5)+(i-1)*.24,vals,width=.23,color=METHOD_COLORS[method],label=LABELS[method])
    axes[1].axhline(0,color='#666666',lw=.8);axes[1].set_xticks(range(5),[COMP_LABELS[k] for k in COMPONENTS],rotation=23)
    axes[1].set(ylabel='相对TIME_FIRST的分项上界变化 / mW',title='分项变化：算法样本均值－基线')
    axes[1].legend(frameon=False,fontsize=9)
    for ax in axes:ax.grid(axis='y',alpha=.15)
    store(fig,'图04_五项功率构成及相对变化','保持50%活动假设；分项上下界另存CSV；不以堆叠或中点替代EXACT，部署映射不更新。',source,top=.78)
    from experiments.real_heterogeneous.period_joint_screen.core import save
    save(folder/'plot_manifest.json',dict(font='Microsoft YaHei',dpi=600,pdf_fonttype=42,
        palette=PALETTE,figure_groups=4,sample_set_status=summary['status'],n_by_method={s['method']:s['n'] for s in summary['statistics']},
        std='sample ddof=1',rta_plots_generated=False))
