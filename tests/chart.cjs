const fs = require('node:fs');
const vm = require('node:vm');
const assert = require('node:assert/strict');
const elements = new Map();
const element = () => ({value:'', checked:false, textContent:'', style:{}, children:[],
  appendChild(x){this.children.push(x)}, append(...x){this.children.push(...x)},
  replaceChildren(){this.children=[]},getContext(){return {}},classList:{toggle(){},remove(){}}});
const document = {getElementById(id){if(!elements.has(id))elements.set(id,element());return elements.get(id)},
  createElement:element, createTextNode(text){return {textContent:text}}};
const ctx = vm.createContext({document, console, Chart:class {constructor(_,config){this.config=config}destroy(){}}});
vm.runInContext(fs.readFileSync('app.js','utf8').replace(/boot\(\);\s*$/, ''),ctx);
ctx.geo = JSON.parse(fs.readFileSync('config/geography.json','utf8'));
vm.runInContext('state.geography=geo; state.weatherStatus="loaded"; buildAreaOptions()',ctx);
assert.equal(elements.get('areaSelect').children.length,2); // CWA + regions only
const selected = document.getElementById('areaSelect');
const rows = [
  {date:'2023-08-01',edKnown:true,edVisits:4,edRate:0.4,advisoryPct:50,warningPct:0},
  {date:'2023-08-02',edKnown:false,edVisits:null,edRate:null,advisoryPct:0,warningPct:0},
  {date:'2023-08-03',edKnown:true,edVisits:0,edRate:0,advisoryPct:0,warningPct:0}
];
ctx.rows=rows;
vm.runInContext(`state.weatherRegion.set('2023-08-01|1',
 {population_2020:100,peak_heat_index_f:110,high_f:95,weather_sources:"KMSY"});
 state.weatherRegion.set('2023-08-01|2',
 {population_2020:300,peak_heat_index_f:100,high_f:90,weather_sources:"KBTR",fallback_used:"1"});
 for(const id of ['3','9'])state.weatherRegion.set('2023-08-01|'+id,
 {population_2020:100,peak_heat_index_f:100,high_f:90,weather_sources:"OTHER"});`,ctx);
selected.value='all';
const metric=document.getElementById('timelineMetric');
metric.value='peak_heat_index_f';
vm.runInContext('renderChart(rows)',ctx);
const outcome=vm.runInContext('state.chart.config',ctx);
const exposure=vm.runInContext('state.exposureChart.config',ctx);
assert.deepEqual([...outcome.data.labels],[...exposure.data.labels]);
assert.deepEqual([...outcome.data.datasets[0].data],[.4,null,0]);
assert.equal(outcome.data.datasets.length,1);
const wx=exposure.data.datasets.filter(d=>d.yAxisID==='yWeather');
assert.equal(wx.length,1);
// The bar chart's default zero baseline belongs only to headline coverage.
assert.equal(exposure.options.scales.yCoverage.min,0);
assert.equal(exposure.options.scales.yCoverage.max,100);
assert.equal(exposure.options.scales.yWeather.beginAtZero,false);
assert.equal(wx[0].data[0],61000/600);
assert.equal(wx[0].data[1],null);
assert.ok(wx[0].sources[0].includes('KBTR (fallback)'));
selected.value='region:1';
metric.value='high_f';
vm.runInContext('renderChart(rows)',ctx);
assert.equal(vm.runInContext('state.exposureChart.config.data.datasets[0].data[0]',ctx),95);
metric.value='none';
vm.runInContext('renderChart(rows)',ctx);
assert.equal(vm.runInContext('state.exposureChart.config.data.datasets.length',ctx),2);
assert.equal(exposure.options.scales.x.ticks.callback.call({getLabelForValue:()=> '2023-08-01'},0),'08-01');
console.log('Chart integration passed: shared dates, rate units, missing vs zero, weighted exposure, and one weather selector.');
