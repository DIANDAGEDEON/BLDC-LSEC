function train_embedded_trim(splitInput, outputDir)
% Fit an ANN correction to the firmware's filtered speed using the frozen split.
path = fullfile(splitInput,"training_table.csv");
T = readtable(path, TextType="string");
assert(all(ismember(T.split,["train","validation","test"])));
groups=findgroups(T.condition);
assert(all(splitapply(@(s)numel(unique(s)),T.split,groups)==1));
X = round([T.period_rpm,T.period_change_rpm,100*T.duty_pct,100*T.duty_change_pct, ...
    T.bemf_to_midpoint_counts,1000*T.bus_v,T.feedback_age_ms,T.firmware_rpm-T.period_rpm]);
Y = T.encoder_rpm-T.firmware_rpm;
eligible = logical(T.model_eligible);
tr = eligible & T.split=="train";
va = eligible & T.split=="validation";
te = eligible & T.split=="test";
assert(all(isfinite(X(eligible,:)),"all") && all(isfinite(Y(eligible))));
mu = round(mean(X(tr,:),1));
s = std(X(tr,:),0,1);
s(s < 0.5)=1;
gainQ16 = round(65536./s);
bound = ceil(262144./gainQ16);
Z = min(4,max(-4,(X-mu).*gainQ16/65536));
limit = 8;

rng(4817,'twister');
layers=[featureInputLayer(size(Z,2),Normalization="none"); fullyConnectedLayer(8); reluLayer;
        fullyConnectedLayer(4); reluLayer; fullyConnectedLayer(1)];
options=trainingOptions('adam', MaxEpochs=28, MiniBatchSize=256, InitialLearnRate=0.001, ...
    ValidationData={single(Z(va,:)),single(max(-limit,min(limit,Y(va)))/limit)}, ...
    ValidationFrequency=50, ValidationPatience=6, OutputNetwork='best-validation', ...
    Shuffle='every-epoch', Verbose=false, Plots='none', ExecutionEnvironment='cpu');
net=trainnet(single(Z(tr,:)),single(max(-limit,min(limit,Y(tr)))/limit),layers,'mse',options);
P=net.Learnables;
WB=struct("center",mu,"gainQ16",gainQ16,"bound",bound,"limit",limit);
for q=1:3
    WB.("W"+q)=double(extractdata(P.Value{2*q-1}));
    WB.("b"+q)=double(extractdata(P.Value{2*q}));
end
assert(isequal(size(WB.W1),[8 8]) && isequal(size(WB.W2),[4 8]) && numel(WB.W3)==4);
file=fopen(fullfile(outputDir,"embedded_model.json"),"w");
assert(file>=0);
fwrite(file,jsonencode(WB,PrettyPrint=true));
fclose(file);
rows=T(te,{'run_id','target_rpm','load_condition','host_time_s','encoder_rpm','firmware_rpm'});
D=array2table(X(te,:),'VariableNames',{'period_rpm_q','period_delta_rpm_q','duty_centi_pct', ...
    'duty_delta_centi_pct','bemf_counts','bus_mv','feedback_age_ms','filter_innovation_rpm'});
rows=[rows,D];
rows.floating_trim_rpm = limit*double(minibatchpredict(net,single(Z(te,:)),ExecutionEnvironment="cpu"));
writetable(rows,fullfile(outputDir,"embedded_replay_inputs.csv"));
save(fullfile(outputDir,"embedded_ann.mat"),"net","WB");
fprintf("ANN speed-trim fit. Training=%d validation=%d test=%d.\n",nnz(tr),nnz(va),nnz(te));
end
